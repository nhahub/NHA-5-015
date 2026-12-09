from pyspark import pipelines as dp
from pyspark.sql.dataframe import DataFrame
from pyspark.sql.functions import col
from pyspark.sql import functions as F


@dp.temporary_view(name="order_fulfillment_validated")
def order_fulfillment_validated() -> DataFrame:
    def present(name):
        c = F.col(name)
        return c.isNotNull() & (F.trim(c) != "")

    schema = """
        schema_version INT,
        event_id STRING,
        event_type STRING,
        event_time TIMESTAMP,
        source STRING,
        merchant_id STRING,
        payment_id STRING,
        order_reference STRING,
        fulfillment_status STRING,
        fulfillment_version INT,
        fulfillment_occurred_at TIMESTAMP
    """

    events_payloads = (
        spark.readStream.table("paylensdeltalake.bronze.raw_events")
        .select(col("paylens_payload"))
    )

    events_payloads = events_payloads.withColumn(
        "event_type",
        F.get_json_object(col("paylens_payload"), "$.event_type"),
    )
    events_payloads = events_payloads.filter(col("event_type") == "order_fulfillment_updated")

    events_payloads = events_payloads.select(
        "paylens_payload",
        F.from_json(col("paylens_payload"), schema).alias("payload"),
    )
    parsed = events_payloads.select("paylens_payload", "payload.*")

    merchants = (
        spark.read.table("paylensdeltalake.reference.merchants")
        .select(col("merchant_id").cast("string").alias("Merchant_IDs"))
        .distinct()
    )

    parsed = parsed.join(
        merchants,
        on=(parsed.merchant_id == merchants.Merchant_IDs),
        how="left",
    )

    validated = parsed.withColumn(
        "violations_array",
        F.array_compact(F.array(
            F.when(
                col("schema_version").isNull(),
                "schema_version is missing or invalid",
            ),
            F.when(col("schema_version") != 1, "schema_version is not 1"),
            F.when(col("event_time").isNull(), "event_time is missing or invalid"),
            F.when(~present("event_id"), "event_id is missing"),
            F.when(~present("source"), "source is missing"),
            F.when(~present("payment_id"), "payment_id is missing"),
            F.when(~present("order_reference"), "order_reference is missing"),
            F.when(~present("fulfillment_status"), "fulfillment_status is missing"),
            F.when(~present("merchant_id"), "merchant_id is missing"),
            F.when(
                present("merchant_id") & col("Merchant_IDs").isNull(),
                "unknown merchant",
            ),
            F.when(
                col("fulfillment_version").isNull(),
                "fulfillment_version is missing or invalid",
            ),
            F.when(col("fulfillment_version") < 1, "fulfillment_version must be positive"),
            F.when(
                col("fulfillment_occurred_at").isNull(),
                "fulfillment_occurred_at is missing or invalid",
            ),
        )),
    )

    return validated.drop("Merchant_IDs")
