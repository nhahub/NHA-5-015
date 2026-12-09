from pyspark import pipelines as dp
from pyspark.sql.dataframe import DataFrame
from pyspark.sql.functions import col
from pyspark.sql import functions as F


@dp.temporary_view(name="capture_res_validated")
def capture_res_validated() -> DataFrame:
    def present(name):
        c = F.col(name)
        return c.isNotNull() & (F.trim(c) != "")

    schema = """
        schema_version INT,
        event_id STRING,
        event_type STRING,
        event_time TIMESTAMP,
        source STRING,
        capture_id STRING,
        payment_id STRING,
        attempt_id STRING,
        merchant_id STRING,
        order_reference STRING,
        capture_mode STRING,
        processor STRING,
        authorization_reference STRING,
        processor_capture_reference STRING,
        processor_event_time TIMESTAMP,
        status STRING,
        captured_amount_minor LONG,
        currency STRING,
        failure STRUCT<
            code: STRING,
            processor_code: STRING,
            processor_reason: STRING,
            retryable: BOOLEAN
        >,
        retry STRUCT<
            owner: STRING,
            state: STRING,
            next_retry_at: TIMESTAMP
        >,
        follow_up_at TIMESTAMP
    """

    events_payloads = (
        spark.readStream.table("paylensdeltalake.bronze.raw_events")
        .select(col("paylens_payload"))
    )

    events_payloads = events_payloads.withColumn(
        "event_type",
        F.get_json_object(col("paylens_payload"), "$.event_type"),
    )
    events_payloads = events_payloads.filter(col("event_type") == "capture_result")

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

    processors = (
        spark.read.table("paylensdeltalake.reference.merchant_processor_accounts")
        .select(col("processor").cast("string").alias("Processor_Codes"))
        .distinct()
    )

    parsed = parsed.join(
        processors,
        on=(parsed.processor == processors.Processor_Codes),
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
            F.when(~present("capture_id"), "capture_id is missing"),
            F.when(~present("payment_id"), "payment_id is missing"),
            F.when(~present("attempt_id"), "attempt_id is missing"),
            F.when(~present("order_reference"), "order_reference is missing"),
            F.when(~present("capture_mode"), "capture_mode is missing"),
            F.when(~present("authorization_reference"), "authorization_reference is missing"),
            F.when(~present("status"), "status is missing"),
            F.when(~present("merchant_id"), "merchant_id is missing"),
            F.when(
                present("merchant_id") & col("Merchant_IDs").isNull(),
                "unknown merchant",
            ),
            F.when(~present("processor"), "processor is missing"),
            F.when(
                present("processor") & col("Processor_Codes").isNull(),
                "unknown processor",
            ),
            F.when(~present("currency"), "currency is missing"),
            F.when(
                present("currency") & ~col("currency").isin("USD", "EUR", "EGP"),
                "currency must be USD, EUR or EGP",
            ),
            F.when(
                present("capture_mode") & (col("capture_mode") != "automatic"),
                "capture_mode must be automatic",
            ),
            F.when(
                present("status") & ~col("status").isin("succeeded", "failed", "pending"),
                "unsupported capture status",
            ),
            F.when(
                (col("status") == "succeeded") & ~present("processor_capture_reference"),
                "processor_capture_reference is missing",
            ),
            F.when(
                (col("status") == "succeeded")
                & (
                    col("captured_amount_minor").isNull()
                    | (col("captured_amount_minor") <= 0)
                ),
                "captured_amount_minor must be positive for successful capture",
            ),
            F.when(
                (col("status") == "failed") & ~present("failure.code"),
                "failure.code is required for failed capture",
            ),
            F.when(
                col("processor_event_time").isNull()
                & F.get_json_object(col("paylens_payload"), "$.processor_event_time").isNotNull(),
                "processor_event_time is invalid",
            ),
            F.when(
                col("follow_up_at").isNull()
                & F.get_json_object(col("paylens_payload"), "$.follow_up_at").isNotNull(),
                "follow_up_at is invalid",
            ),
            F.when(
                col("retry.next_retry_at").isNull()
                & F.get_json_object(col("paylens_payload"), "$.retry.next_retry_at").isNotNull(),
                "retry.next_retry_at is invalid",
            ),
            F.when(
                (col("status")=="failed") & (col("retry.state") == "scheduled") & (col("retry.next_retry_at").isNull()),
                "retry.next_retry_at is required for failed capture with retry.scheduled"
            ),
        )),
    )

    # rename the column of authorization_reference to processor_auth_reference
    validated = validated.withColumnRenamed("authorization_reference", "processor_auth_reference")

    return validated.drop("Merchant_IDs", "Processor_Codes")
