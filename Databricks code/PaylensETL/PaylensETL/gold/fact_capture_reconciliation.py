from pyspark import pipelines as dp
from pyspark.sql import functions as F
from pyspark.sql.functions import col
from pyspark.sql.dataframe import DataFrame


@dp.table(
    name="paylensdeltalake.gold.fact_capture_reconciliation",
    comment="Fact table reconciling expected/captured events against processor settlement records",
    spark_conf={"spark.sql.session.timeZone": "UTC"},
)
def fact_capture_reconciliation() -> DataFrame:
    settlement_columns = [
        "entry_id",
        "merchant_id",
        "processor",
        "processor_account_id",
        "report_id",
        "processor_capture_id",
        "gross_amount",
        "gross_settlement_amount",
        "settlement_currency",
        "transaction_currency",
        "record_status",
        "fx_rate",
        "settlement_date",
    ]

    settlement_df = spark.read.table("paylensdeltalake.silver.settlement").select(*settlement_columns)
     
    # 2) Capture ledger records
    capture_ledger_df = spark.read.table("paylensdeltalake.gold.capture_ledger").select(
        "merchant_id",
        "processor",
        "processor_account_id",
        "processor_capture_reference",
        "captured_amount_minor",
        "currency",
        "expected_settlement_date",
    )

    # 3) Reconcile capture ledger and settlement
    joined_df = (
        capture_ledger_df.alias("cap")
        .join(
            settlement_df.alias("stl"),
            on=(
                (col("cap.merchant_id") == col("stl.merchant_id"))
                & (col("cap.processor_capture_reference") == col("stl.processor_capture_id"))
                & (col("cap.processor") == col("stl.processor"))
                & (col("cap.processor_account_id") == col("stl.processor_account_id"))
            ),
            how="full_outer",
        )
    )

    capture_ref = F.coalesce(
        col("cap.processor_capture_reference"),
        col("stl.processor_capture_id"),
    )

    merchant_id_col = F.coalesce(
        col("cap.merchant_id"),
        col("stl.merchant_id"),
    )

    captured_amount = col("cap.captured_amount_minor").cast("decimal(28,8)") / F.lit(100)

    reconciliation_status_expr = (
        F.when(col("cap.processor_capture_reference").isNull(), F.lit("unmatched_settlement"))
        .when(col("stl.processor_capture_id").isNull(), F.lit("unsettled"))
        .when(
            col("cap.currency").isNotNull()
            & col("stl.transaction_currency").isNotNull()
            & (col("cap.currency") != col("stl.transaction_currency")),
            F.lit("currency_mismatch"),
        )
        .when(
            col("cap.captured_amount_minor").isNotNull()
            & col("stl.gross_amount").isNotNull()
            & (captured_amount != col("stl.gross_amount").cast("decimal(28,8)")),
            F.lit("amount_mismatch"),
        )
        .otherwise(F.lit("matched"))
    )

    fact_recon = joined_df.select(
        capture_ref.alias("capture_reference"),
        merchant_id_col.alias("merchant_id"),
        col("stl.report_id").alias("settlement_report_id"),
        col("stl.entry_id").alias("settlement_entry_id"),
        col("cap.captured_amount_minor").alias("captured_amount_minor"),
        col("stl.gross_amount").alias("gross_amount"),
        col("stl.gross_settlement_amount").alias("gross_settlement_amount"),
        col("cap.currency").alias("capture_currency"),
        col("stl.settlement_currency").alias("settlement_currency"),
        col("stl.transaction_currency").alias("transaction_currency"),
        col("stl.record_status").alias("settlement_status"),
        col("stl.fx_rate").cast("decimal(28,12)").alias("fx_rate"),
        col("cap.expected_settlement_date").cast("date").alias("expected_settlement_date"),
        col("stl.settlement_date").cast("date").alias("settlement_date"),
        reconciliation_status_expr.cast("string").alias("reconciliation_status"),
    )

    return fact_recon