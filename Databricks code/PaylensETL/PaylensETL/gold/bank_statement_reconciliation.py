"""Lakeflow source: conservative one-to-one payout/bank reconciliation.

See bank_statement_reconciliation_README.md before deploying: account identity,
reference uniqueness and bank debit conventions must be confirmed with your team.
"""

from pyspark import pipelines as dp
from pyspark.sql import DataFrame, Window
from pyspark.sql import functions as F


def _nonblank(name):
    return F.col(name).isNotNull() & (F.length(F.trim(F.col(name))) > 0)

latest_payout = (
    Window.partitionBy("processor", "processor_account_id", "payout_id")
    .orderBy(F.col("updated_at").desc())
)

@dp.materialized_view(
    name="paylensdeltalake.gold.bank_statement_reconciliation",
    comment=(
        "One-to-one payout/bank reconciliation with unmatched records retained. "
        "Repeated references are flagged without many-to-many joins. "
        "Account matching requires identical canonical account IDs."
    ),
    spark_conf={"spark.sql.session.timeZone": "UTC"},
)
def bank_statement_reconciliation() -> DataFrame:
    payouts = (
        spark.read.table("paylensdeltalake.silver.payouts").withColumn("_rn", F.row_number().over(latest_payout))
        .filter(F.col("_rn") == 1)
        .drop("_rn")
    )
    bank = spark.read.table("paylensdeltalake.silver.bank_statement")
    # Trim references only. Do not fuzzy-match references, amounts or dates.
    payouts = payouts.withColumn(
        "_reference",
        F.when(_nonblank("bank_transfer_reference"), F.trim("bank_transfer_reference")),
    ).withColumn("_has_payout", F.lit(True))

    bank = bank.withColumn(
        "_reference",
        F.when(_nonblank("transfer_reference"), F.trim("transfer_reference")),
    ).withColumn("_has_bank", F.lit(True))

    reference_keys = ["merchant_id", "_reference"]
    references = payouts.select(
        *reference_keys, F.lit(1).alias("_p_count"), F.lit(0).alias("_b_count")
    ).unionByName(bank.select(
        *reference_keys, F.lit(0).alias("_p_count"), F.lit(1).alias("_b_count")
    ))
    counts = references.groupBy(*reference_keys).agg(
        F.sum("_p_count").alias("_p_count"),
        F.sum("_b_count").alias("_b_count"),
    )
    payouts = payouts.join(counts, reference_keys, "left").alias("p")
    bank = bank.join(counts, reference_keys, "left").alias("b")

    candidates = payouts.join(
        bank,
        (F.col("p.merchant_id") == F.col("b.merchant_id"))
        & (F.col("p._reference") == F.col("b._reference"))
        & (F.col("p._p_count") == 1)
        & (F.col("b._b_count") == 1),
        "full",
    )

    has_payout = F.coalesce(F.col("p._has_payout"), F.lit(False))
    has_bank = F.coalesce(F.col("b._has_bank"), F.lit(False))
    p_count = F.coalesce(F.col("p._p_count"), F.col("b._p_count"), F.lit(0))
    b_count = F.coalesce(F.col("p._b_count"), F.col("b._b_count"), F.lit(0))
    ambiguous = (p_count > 0) & (b_count > 0) & ((p_count > 1) | (b_count > 1))
    reference = F.coalesce(F.col("p._reference"), F.col("b._reference"))

    
    payout_amount = F.col("p.payout_amount")
    credit = F.col("b.credit_amount")
    debit = F.coalesce(F.col("b.debit_amount"), F.lit(0))
    missing_currency = (
        (has_payout & ~_nonblank("p.currency")) | (has_bank & ~_nonblank("b.currency"))
    )

    account_missing = ~_nonblank("p.beneficiary_account_id") | ~_nonblank("b.bank_account_id")
    account_differs = F.col("p.beneficiary_account_id") != F.col("b.bank_account_id")

    payout_status = F.col("p.status")
    sent_at = F.col("p.sent_at")
    expected_arrival = F.col("p.expected_arrival_date")
    booking_date = F.col("b.booking_date")

    payout_only_status = (
        F.when(payout_status == "FAILED", "payout_failure_reported")
        .when(payout_status == "RETURNED", "payout_returned")
        .when(payout_status == "SCHEDULED", "payout_not_sent")
        # The remaining status in Silver clean is SENT.
        .when(reference.isNull() | (F.trim(reference) == ""), "missing_transfer_reference")
        .when(ambiguous, "ambiguous_transfer_reference")
        .when(expected_arrival.isNull(), "arrival_date_unknown")
        .when(F.current_date() > expected_arrival, "overdue_missing_bank_entry")
        .otherwise("pending_arrival")
    )

    bank_only_status = (
        F.when(reference.isNull(), "missing_transfer_reference")
        .when(ambiguous, "ambiguous_transfer_reference")
        .otherwise("unmatched_bank_entry")
    )

    payout_bank_status = (
        F.when(ambiguous, "transfer_reference is not unique for the same merchant and processor")
        .when(account_missing, "missing_account")
        .when(account_differs, "account_mismatch_or_mapping_required")
        .when(missing_currency,"missing_currency")
        .when(F.col("p.currency") != F.col("b.currency"), "currency_mismatch")
        .when(payout_status == "RETURNED", "payout_returned_review")
        .when(debit > 0, "bank_debit_present")
        .when(credit.isNull() | payout_amount.isNull(), "invalid_amount")
        .when(booking_date.isNull(), "missing_booking_date")
        .when(
            payout_status.isin("SCHEDULED", "FAILED") | sent_at.isNull(),
            "bank_credit_without_confirmed_payout",
        )
        .when(credit != payout_amount, "amount_mismatch")
        .otherwise("matched")
    )

    status = (
        F.when(has_payout & has_bank, payout_bank_status)
        .when(has_payout & ~has_bank, payout_only_status)
        .when(~has_payout & has_bank, bank_only_status)
        .otherwise("unknown")
    )

    return candidates.select(
        reference.alias("transfer_reference"),
        F.coalesce(F.col("p.merchant_id"), F.col("b.merchant_id")).alias("merchant_id"),
        F.coalesce(F.col("p.beneficiary_account_id"), F.col("b.bank_account_id"))
        .alias("beneficiary_account_id"),
        F.col("p.payout_id").alias("payout_id"),
        F.col("b.currency").alias("bank_currency"),
        credit.alias("bank_credit_amount"),
        F.col("b.debit_amount").alias("bank_debit_amount"),
        F.col("p.currency").alias("payout_currency"),
        payout_amount.alias("payout_amount"),
        F.col("p.sent_at").alias("payout_sent_at"),
        F.col("p.scheduled_at").alias("payout_scheduled_at"),
        F.col("b.booking_date").alias("booking_date"),
        F.col("p.expected_arrival_date").alias("expected_arrival_date"),
        status.alias("reconciliation_status"),
    )
