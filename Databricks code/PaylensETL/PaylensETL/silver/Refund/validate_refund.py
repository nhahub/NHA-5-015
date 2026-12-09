from pyspark import pipelines as dp
from pyspark.sql.dataframe import DataFrame
from pyspark.sql.functions import col
from pyspark.sql import functions as F


@dp.temporary_view(
    name="refund_validated",
    spark_conf={"spark.sql.session.timeZone": "UTC"},
)
def refund_validated() -> DataFrame:
    def present(name):
        c = col(name)
        return c.isNotNull() & (F.trim(c) != "")

    schema = """
        schema_version STRING,
        event_id STRING,
        event_type STRING,
        event_time TIMESTAMP,
        refund_version INT,
        update_source STRING,
        data STRUCT<
            refund_id: STRING,
            merchant_id: STRING,
            order_reference: STRING,
            payment_id: STRING,
            processor: STRING,
            processor_refund_id: STRING,
            refund_amount_minor: LONG,
            currency: STRING,
            refund_reason: STRING,
            status: STRING,
            status_reason_code: STRING,
            status_reason_message: STRING,
            requested_at: TIMESTAMP,
            status_updated_at: TIMESTAMP,
            refund_reference: STRING
        >,
        _corrupt_record STRING
    """

    events_payloads = (
        spark.readStream.table("paylensdeltalake.bronze.raw_events")
        .select("paylens_payload")
        .filter(F.get_json_object(col("paylens_payload"), "$.event_type") == "refund.updated")
    )

    parsed = (
        events_payloads.select(
            "paylens_payload",
            F.from_json(
                col("paylens_payload"), schema, {"columnNameOfCorruptRecord": "_corrupt_record"}
            ).alias("payload"),
        )
        .select("paylens_payload", "payload.*")
        .select("*", "data.*")
        .drop("data")
    )

    merchants = (
        spark.read.table("paylensdeltalake.reference.merchant_processor_accounts")
        .select(col("merchant_id").cast("string").alias("Merchant_IDs") , col("processor").alias("Processor_Codes"))
        .distinct()
    )
    parsed = parsed.join(merchants, (parsed.merchant_id == merchants.Merchant_IDs) & (parsed.processor == merchants.Processor_Codes), "left")

    required_strings = (
        "schema_version", "event_id", "event_type", "update_source",
        "refund_id", "merchant_id", "order_reference", "payment_id",
        "processor", "currency", "status",
    )
    validated = parsed.withColumn(
        "violations_array",
        F.array_compact(F.array(
            *(F.when(~present(name), f"{name} is missing") for name in required_strings),
            F.when(col("_corrupt_record").isNotNull(), "refund payload does not match schema"),
            F.when(
                present("schema_version") & (col("schema_version") != "1"),
                "schema_version is not 1.0",
            ),
            F.when(
                present("event_type") & (col("event_type") != "refund.updated"),
                "event_type is not refund.updated",
            ),
            F.when(col("event_time").isNull(), "event_time is missing or invalid"),
            F.when(col("refund_version").isNull(), "refund_version is missing or invalid"),
            F.when(col("refund_version") < 1, "refund_version must be positive"),
            F.when(present("merchant_id") & col("Merchant_IDs").isNull(), "unknown merchant"),
            F.when(present("processor") & col("Processor_Codes").isNull(), "unknown processor"),
            F.when(col("refund_amount_minor").isNull(), "refund_amount_minor is missing or invalid"),
            F.when(col("refund_amount_minor") <= 0, "refund_amount_minor must be positive"),
            F.when(
                present("currency") & ~col("currency").isin("USD", "EUR", "EGP"),
                "currency is not USD, EUR or EGP",
            ),
            F.when(col("requested_at").isNull(), "requested_at is missing or invalid"),
            F.when(col("status_updated_at").isNull(), "status_updated_at is missing or invalid"),
        )),
    )
    return validated.drop("Merchant_IDs", "Processor_Codes" , "_corrupt_record" , "paylens_payload")
