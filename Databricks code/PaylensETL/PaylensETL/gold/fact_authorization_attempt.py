from pyspark import pipelines as dp
from pyspark.sql import functions as F
from pyspark.sql.functions import col
from pyspark.sql.dataframe import DataFrame


@dp.table(
    name="paylensdeltalake.gold.fact_authorization_attempt",
    comment="Fact table containing authorization attempts combining request and response events",
    spark_conf={"spark.sql.session.timeZone": "UTC"},
)
def fact_authorization_attempt() -> DataFrame:
    # Blocking violation reasons that exclude records from broken silver tables
    blocking_reasons_list = [
        "event_id is missing",
        "attempt_id is missing",
        "payment_id is missing",
        "order_reference is missing",
        "merchant_id is missing",
        "unknown merchant",
        "processor is missing",
        "unknown processor",
        "currency is missing",
        "currency must be USD, EUR or EGP",
        "requested_amount_minor is not positive",
        "event_time is missing or invalid",
    ]
    blocking_reasons = F.array(*[F.lit(r) for r in blocking_reasons_list])

    req_columns = [
        "attempt_id",
        "payment_id",
        "order_reference",
        "source",
        "merchant_id",
        "channel",
        "requested_amount_minor",
        F.col("currency").alias("req_currency"),
        "terminal_id",
        "payment_token",
        F.col("event_time").alias("req_event_time"),
    ]

    res_columns = [
        "attempt_id",
        "processor",
        "authorized_amount_minor",
        F.col("currency").alias("res_currency"),
        "status",
        F.col("decline.reason").alias("decline_reason"),
        "error",
        "action",
        F.col("event_time").alias("res_event_time"),
        F.col("processor_auth_reference").alias("authorization_reference"),
    ]

    # 1) Authorization requests (valid + non-blocking broken)
    valid_req = spark.read.table("paylensdeltalake.silver.auth_req").select(*req_columns)
    valid_broken_req = (
        spark.read.table("paylensdeltalake.silver.broken_auth_req")
        .filter(F.size(F.array_intersect(F.col("violations_array"), blocking_reasons)) == 0)
        .select(*req_columns)
    )
    req_df = valid_req.unionByName(valid_broken_req).dropDuplicates(["attempt_id"])

    # 2) Authorization responses (valid + non-blocking broken)
    valid_res = spark.read.table("paylensdeltalake.silver.auth_res").select(*res_columns)
    valid_broken_res = (
        spark.read.table("paylensdeltalake.silver.auth_res_broken")
        .filter(F.size(F.array_intersect(F.col("violations_array"), blocking_reasons)) == 0)
        .select(*res_columns)
    )
    res_df = valid_res.unionByName(valid_broken_res).dropDuplicates(["attempt_id"])

    # 3) Join request and response on attempt_id and project target schema
    fact_auth = (
        req_df.alias("req")
        .join(res_df.alias("res"), on="attempt_id", how="left")
        .select(
            col("attempt_id").alias("attempt_id"),
            col("req.payment_id").alias("payment_id"),
            col("req.order_reference").alias("order_reference"),
            col("req.source").alias("source"),
            col("req.merchant_id").alias("merchant_id"),
            col("res.processor").alias("processor"),
            col("req.channel").alias("channel"),
            col("req.requested_amount_minor").alias("requested_amount_minor"),
            col("res.authorized_amount_minor").alias("authorized_amount_minor"),
            col("req.req_currency").alias("req_currency"),
            col("res.res_currency").alias("res_currency"),
            col("req.terminal_id").alias("terminal_id"),
            col("req.payment_token").alias("payment_token"),
            col("res.status").alias("status"),
            F.to_date(F.coalesce(col("req.req_event_time"), col("res.res_event_time"))).alias("attempt_date"),
            col("res.decline_reason").alias("decline_reason"),
            col("res.error").alias("error"),
            col("res.action").alias("action"),
            col("req.req_event_time").alias("req_event_time"),
            col("res.res_event_time").alias("res_event_time"),
            col("res.authorization_reference").alias("authorization_reference"),
        )
    )

    return fact_auth