from pyspark import pipelines as dp
from pyspark.sql import functions as F
from pyspark.sql.functions import col
from pyspark.sql.dataframe import DataFrame


@dp.table(
    name="paylensdeltalake.gold.fact_capture",
    comment="Fact table containing capture events combining expected and result capture records",
    spark_conf={"spark.sql.session.timeZone": "UTC"},
)
def fact_capture() -> DataFrame:
    blocking_reasons_list = [
        "event_id is missing",
        "capture_id is missing",
        "attempt_id is missing",
        "payment_id is missing",
        "order_reference is missing",
        "merchant_id is missing",
        "unknown merchant",
        "processor is missing",
        "unknown processor",
        "currency is missing",
        "currency must be USD, EUR or EGP",
        "processor_capture_reference is missing",
        "expected_amount_minor must be positive",
        "captured_amount_minor must be positive for successful capture",
        "event_time is invalid",
        "processor_event_time is invalid",
    ]
    
    blocking_reasons = F.array(*[F.lit(r) for r in blocking_reasons_list])

    expected_columns = [
        "capture_id",
        "attempt_id",
        "merchant_id",
        "payment_id",
        "order_reference",
        "capture_mode",
        "processor",
        "processor_auth_reference",
        "expected_amount_minor",
        F.col("currency").alias("expected_currency"),
        "expected_capture_at",
        "follow_up_at",
        F.col("event_time").alias("expected_event_time"),
    ]

    result_columns = [
        "capture_id",
        "attempt_id",
        "merchant_id",
        "payment_id",
        "order_reference",
        "capture_mode",
        "processor",
        "processor_capture_reference",
        "processor_auth_reference",
        "status",
        "captured_amount_minor",
        F.col("currency").alias("captured_currency"),
        F.col("failure.code").alias("failure_code"),
        F.col("failure.processor_reason").alias("failure_reson"),
        F.col("failure.retryable").alias("retryable"),
        F.col("retry.state").alias("retry_state"),
        F.col("retry.next_retry_at").alias("next_retry_at"),
        "follow_up_at",
        F.col("event_time").alias("result_event_time"),
    ]

    # 1) Expected captures (valid + non-blocking broken)
    valid_expected = spark.read.table("paylensdeltalake.silver.capture_expected").select(*expected_columns)
    valid_broken_expected = (
        spark.read.table("paylensdeltalake.silver.capture_expected_broken")
        .filter(F.size(F.array_intersect(F.col("violations_array"), blocking_reasons)) == 0)
        .select(*expected_columns)
    )
    expected_df = valid_expected.unionByName(valid_broken_expected).dropDuplicates(["capture_id"])

    # 2) Capture results (valid + non-blocking broken)
    valid_result = spark.read.table("paylensdeltalake.silver.capture_res").select(*result_columns)
    valid_broken_result = (
        spark.read.table("paylensdeltalake.silver.capture_res_broken")
        .filter(F.size(F.array_intersect(F.col("violations_array"), blocking_reasons)) == 0)
        .select(*result_columns)
    )
    result_df = valid_result.unionByName(valid_broken_result).dropDuplicates(["capture_id"])

    # 3) Combine expected and result on capture_id
    fact_cap = (
        expected_df.alias("exp")
        .join(result_df.alias("res"), on="capture_id", how="full_outer")
        .select(
            col("capture_id").alias("capture_id"),
            F.coalesce(col("res.attempt_id"), col("exp.attempt_id")).alias("attempt_id"),
            F.coalesce(col("res.merchant_id"), col("exp.merchant_id")).alias("merchant_id"),
            F.coalesce(col("res.payment_id"), col("exp.payment_id")).alias("payment_id"),
            F.coalesce(col("res.order_reference"), col("exp.order_reference")).alias("order_reference"),
            F.coalesce(col("res.capture_mode"), col("exp.capture_mode")).alias("capture_mode"),
            F.coalesce(col("res.processor"), col("exp.processor")).alias("processor"),
            col("res.processor_capture_reference").alias("processor_capture_reference"),
            F.coalesce(col("res.processor_auth_reference"), col("exp.processor_auth_reference")).alias("authorization_reference"),
            col("res.status").alias("status"),
            col("exp.expected_amount_minor").alias("expected_amount_minor"),
            col("res.captured_amount_minor").alias("captured_amount_minor"),
            col("exp.expected_currency").alias("expected_currency"),
            col("res.captured_currency").alias("captured_currency"),
            col("res.failure_code").alias("failure_code"),
            col("res.failure_reson").alias("failure_reson"),
            col("res.retryable").alias("retryable"),
            col("res.retry_state").alias("retry_state"),
            col("res.next_retry_at").alias("next_retry_at"),
            F.coalesce(col("res.next_retry_at"), col("res.follow_up_at")).alias("retry_follow_up_at"),
            col("exp.expected_capture_at").alias("expected_capture_at"),
            F.coalesce(col("exp.follow_up_at"), col("res.follow_up_at")).alias("follow_up_at"),
            col("exp.expected_event_time").alias("expected_event_time"),
            col("res.result_event_time").alias("result_event_time"),
            F.when(col("res.status") == "succeeded", F.to_date(col("res.result_event_time"))).alias("captured_date"),
        )
    )

    return fact_cap