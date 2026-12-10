from pyspark import pipelines as dp
from pyspark.sql import DataFrame, Window
from pyspark.sql import functions as F
from pyspark.sql.functions import col


@dp.materialized_view(
    name="paylensdeltalake.gold.fact_payout_reconciliation",
    spark_conf={"spark.sql.session.timeZone": "UTC"},
)
def fact_payout_reconciliation() -> DataFrame:
    # 1. Deduplicate settlement entries to the latest report_version per entry_id
    settlement_window = Window.partitionBy(
        "processor", "processor_account_id", "entry_id"
    ).orderBy(col("report_version").desc(), col("ingested_at").desc())

    settlement_latest = (
        spark.read.table("paylensdeltalake.silver.settlement")
        .withColumn("_rn", F.row_number().over(settlement_window))
        .filter(col("_rn") == 1)
        .drop("_rn")
    )

    # 2. Deduplicate payouts to the latest status snapshot per payout_id
    payout_window = Window.partitionBy(
        "processor", "processor_account_id", "payout_id"
    ).orderBy(col("updated_at").desc(), col("ingested_at").desc())

    payouts_latest = (
        spark.read.table("paylensdeltalake.silver.payouts")
        .withColumn("_rn", F.row_number().over(payout_window))
        .filter(col("_rn") == 1)
        .drop("_rn")
    )
# 3. Deduplicate allocations per allocation_id, then roll up to entry_id
    alloc_window = Window.partitionBy(
        "processor", "processor_account_id", "allocation_id"
    ).orderBy(col("created_at").desc(), col("ingested_at").desc())

    allocations_by_entry = (
        spark.read.table("paylensdeltalake.silver.payout_allocations_clean")
        .withColumn("_rn", F.row_number().over(alloc_window))
        .filter(col("_rn") == 1)
        .groupBy("processor", "processor_account_id", "entry_id")
        .agg(
            F.first("payout_id", ignorenulls=True).alias("payout_id"),
            F.countDistinct("payout_id").alias("_entry_payout_count"),
            F.sum("allocated_net_amount").alias("allocated_net_amount"),
        )
    )

    # 4. Join entries to allocations and aggregate to (merchant_id, settlement_batch_id)
    batch_summary = (
        settlement_latest.alias("s")
        .join(
            allocations_by_entry.alias("a"),
            on=["processor", "processor_account_id", "entry_id"],
            how="left",
        )
        .groupBy("processor", "processor_account_id", "merchant_id", "settlement_batch_id")
        .agg(
            F.max("s.settlement_date").alias("settlement_date"),
            F.first("s.settlement_currency", ignorenulls=True).alias("settlement_currency"),
            F.sum("s.net_amount").cast("decimal(18,2)").alias("settlement_net_amount"),
            F.first("a.payout_id", ignorenulls=True).alias("payout_id"),
            F.countDistinct("a.payout_id").alias("_batch_payout_count"),
            F.sum("a.allocated_net_amount").cast("decimal(18,2)").alias("allocated_net_amount"),
        )
    )

    # Track total allocated amount per payout_id (handles 1 payout covering multiple batches)
    payout_total_allocated = (
        batch_summary.filter(col("payout_id").isNotNull())
        .groupBy("processor", "processor_account_id", "payout_id")
        .agg(
            F.sum("allocated_net_amount").cast("decimal(18,2)").alias("_total_payout_allocated")
        )
    )

    # 5. Left join to payouts so unallocated settlement batches remain visible
    joined = (
        batch_summary.alias("b")
        .join(
            payouts_latest.alias("p"),
            on=["processor", "processor_account_id", "payout_id"],
            how="left",
        )
        .join(
            payout_total_allocated.alias("pa"),
            on=["processor", "processor_account_id", "payout_id"],
            how="left",
        )
    )

    # 6. Derive reconciliation_status and project exact Gold schema
    reconciliation_status = (
        F.when(col("b.payout_id").isNull(), F.lit("UNALLOCATED"))
        .when(col("b._batch_payout_count") > 1, F.lit("SPLIT_ACROSS_PAYOUTS"))
        .when(col("p.payout_id").isNull(), F.lit("MISSING_PAYOUT"))
        .when(col("p.status").isin("FAILED", "RETURNED"), F.concat(F.lit("PAYOUT_"), col("p.status")))
        .when(col("b.settlement_currency") != col("p.currency"), F.lit("CURRENCY_MISMATCH"))
        .when(
            (col("b.allocated_net_amount") != col("b.settlement_net_amount"))
            | (col("pa._total_payout_allocated") != col("p.payout_amount")),
            F.lit("AMOUNT_MISMATCH"),
        )
        .when(col("p.status") == "SCHEDULED", F.lit("SCHEDULED"))
        .when(col("p.status") == "SENT", F.lit("RECONCILED"))
        .otherwise(F.lit("UNKNOWN"))
    )

    return joined.select(
        col("b.merchant_id").alias("merchant_id"),
        col("b.payout_id").alias("payout_id"),
        col("b.settlement_batch_id").alias("settlement_batch_id"),
        col("b.settlement_date").alias("settlement_date"),
        F.to_date(col("p.sent_at")).alias("payout_sent_date"),
        col("p.currency").alias("payout_currency"),
        col("b.settlement_currency").alias("settlement_currency"),
        col("p.payout_amount").alias("payout_amount"),
        col("b.settlement_net_amount").alias("settlement_net_amount"),
        reconciliation_status.alias("reconciliation_status"),
    )