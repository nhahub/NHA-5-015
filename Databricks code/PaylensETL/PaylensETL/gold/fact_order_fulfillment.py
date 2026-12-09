"""Lakeflow pipeline source: latest fulfillment state per merchant/order.

Run as a Databricks pipeline source, not as a standalone Python script.
"""

from pyspark import pipelines as dp
from pyspark.sql import DataFrame, Window
from pyspark.sql import functions as F


@dp.materialized_view(
    name="paylensdeltalake.gold.fact_order_fulfillment",
    comment=(
        "Latest fulfillment state per merchant_id/order_reference, selected by "
        "fulfillment_version and event_time. Contains clean silver records only."
    ),
    spark_conf={"spark.sql.session.timeZone": "UTC"},
)
def fact_order_fulfillment() -> DataFrame:
    fulfillment = spark.read.table(
        "paylensdeltalake.silver.order_fulfillment"
    ).select(
        "order_reference",
        "merchant_id",
        "event_time",
        "fulfillment_status",
        "fulfillment_version",
        "fulfillment_occurred_at",
        "event_id",
    )

    # An order reference is unique only within a merchant. Invalid keys should
    # already be quarantined in silver; do not merge them into a null-key order.
    fulfillment = fulfillment.filter(
        F.col("merchant_id").isNotNull()
        & (F.length(F.trim(F.col("merchant_id"))) > 0)
        & F.col("order_reference").isNotNull()
        & (F.length(F.trim(F.col("order_reference"))) > 0)
    )

    # Version is authoritative: a late-arriving old version must not overwrite
    # a newer order state. Event ID and content hash make equal-time ties stable;
    content_hash = F.sha2(
        F.to_json(F.struct(*[F.col(c) for c in sorted(fulfillment.columns)])),
        256,
    )
    latest_order = Window.partitionBy("merchant_id", "order_reference").orderBy(
        F.col("fulfillment_version").desc_nulls_last(),
        F.col("event_time").desc_nulls_last(),
        F.col("event_id").desc_nulls_last(),
        content_hash.desc(),
    )

    return (
        fulfillment.withColumn("_row_number", F.row_number().over(latest_order))
        .filter(F.col("_row_number") == 1)
        .select(
            "order_reference",
            "merchant_id",
            "event_time",
            "fulfillment_status",
            "fulfillment_version",
            "fulfillment_occurred_at",
        )
    )