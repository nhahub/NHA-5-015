"""Lakeflow pipeline definition; run in a Databricks pipeline, not plain Python.

Grain: one row per (merchant_id, payment_id). See fact_payment_README.md
for status definitions, source assumptions, and validation queries.
"""

from pyspark import pipelines as dp
from pyspark.sql import DataFrame, Window
from pyspark.sql import functions as F


SILVER = "paylensdeltalake.silver"


def latest(df: DataFrame, keys: list[str], times: list[str]) -> DataFrame:
    """Select a deterministic latest record without arbitrarily dropping ties."""
    tie_breaker = F.sha2(F.to_json(F.struct(*[F.col(c) for c in sorted(df.columns)])), 256)
    window = Window.partitionBy(*keys).orderBy(
        *[F.col(c).desc_nulls_last() for c in times], tie_breaker.desc()
    )
    return df.withColumn("_rn", F.row_number().over(window)).filter("_rn = 1").drop("_rn")


def clean_source(table: str) -> DataFrame:
    return spark.read.table(f"{SILVER}.{table}").filter(
        F.col("merchant_id").isNotNull()
        & (F.length(F.trim("merchant_id")) > 0)
        & F.col("payment_id").isNotNull()
        & (F.length(F.trim("payment_id")) > 0)
    )


def text_or_null(column: str):
    return F.when(F.length(F.trim(F.col(column))) > 0, F.trim(F.col(column)))


@dp.materialized_view(
    name="paylensdeltalake.gold.fact_payment",
    comment=(
        "Payment lifecycle snapshot: one row per merchant_id/payment_id. "
        "Latest authorization attempt, cumulative successful captures, latest "
        "fulfillment. Settlement and payout are not evaluated."
    ),
    spark_conf={"spark.sql.session.timeZone": "UTC"},
)
def fact_payment() -> DataFrame:
    keys = ["merchant_id", "payment_id"]
    attempt_keys = keys + ["attempt_id"]
    capture_keys = keys + ["capture_id"]

    requests = clean_source("auth_req")
    responses = clean_source("auth_res")
    expected = clean_source("capture_expected")
    captures = clean_source("capture_res")

    # Retain payments found in any lifecycle source, including response-only ones.
    # Prefer request metadata, then auth response, expected capture, capture result.
    def metadata(df, priority):
        processor = F.col("processor") if "processor" in df.columns else F.lit(None).cast("string")
        amount = (
            F.col("requested_amount_minor")
            if "requested_amount_minor" in df.columns
            else F.lit(None).cast("long")
        )
        return df.select(
            *keys, "order_reference", "currency", "event_time", "event_id",
            processor.alias("processor"), amount.alias("requested_amount_minor"),
            F.lit(priority).alias("_priority"),
        )

    events = metadata(requests, 1).unionByName(metadata(responses, 2)).unionByName(
        metadata(expected, 3)
    ).unionByName(metadata(captures, 4))

    # Per-field preference also fills missing request fields from other sources.
    preference = Window.partitionBy(*keys).orderBy(
        F.col("_priority").asc(), F.col("event_time").desc_nulls_last(),
        F.col("event_id").desc_nulls_last(),
        F.sha2(F.to_json(F.struct(*[F.col(c) for c in sorted(events.columns)])), 256).desc(),
    ).rowsBetween(Window.unboundedPreceding, Window.unboundedFollowing)
    base = events
    for field in ["order_reference", "currency", "processor", "requested_amount_minor"]:
        base = base.withColumn(f"_selected_{field}", F.first(field, ignorenulls=True).over(preference))
    base = base.select(
        *keys,
        *[F.col(f"_selected_{c}").alias(c) for c in
          ["order_reference", "currency", "processor", "requested_amount_minor"]],
    ).distinct()

    dates = events.groupBy(*keys).agg(
        F.min("event_time").alias("_first_event_at"),
        F.max("event_time").alias("_last_event_at"),
    )
    request_dates = requests.groupBy(*keys).agg(F.min("event_time").alias("_first_request_at"))

    # First collapse response updates within an attempt. Then select the latest
    # attempt using request time, not the arrival time of a delayed old response.
    req_attempts = latest(requests, attempt_keys, ["event_time", "event_id"]).select(
        *attempt_keys, F.col("event_time").alias("_request_at")
    )
    res_attempts = latest(responses, attempt_keys, ["event_time", "processor_event_time", "event_id"]).select(
        *attempt_keys,
        F.col("event_time").alias("_response_at"),
        F.lower(F.trim("status")).alias("_auth_status"),
        F.col("processor").alias("_auth_processor"),
        F.coalesce(text_or_null("decline.reason"), text_or_null("decline.processor_reason"),
                   text_or_null("error")).alias("_auth_failure"),
    )
    auth = req_attempts.join(res_attempts, attempt_keys, "full").withColumn(
        "_attempt_at", F.coalesce("_request_at", "_response_at")
    )
    auth = latest(auth, keys, ["_attempt_at", "_response_at", "attempt_id"]).select(
        *keys, "_auth_processor", "_auth_failure",
        F.coalesce("_auth_status", F.lit("not_received")).alias("Authorization_status"),
    )

    # A capture ID is one logical capture, even if multiple status events exist.
    # Do not deduplicate by payment_id: multiple legitimate partial captures exist.
    cap_latest = latest(captures, capture_keys, ["event_time", "processor_event_time", "event_id"])
    cap_latest = cap_latest.withColumn("_status", F.lower(F.trim("status")))
    successful = cap_latest.filter(F.col("_status") == "succeeded").join(
        base.select(*keys, F.col("currency").alias("_payment_currency")), keys, "left"
    )
    amount_invalid = (
        F.col("capture_id").isNull()
        | (F.length(F.trim("capture_id")) == 0)
        | F.col("captured_amount_minor").isNull()
        | (F.col("captured_amount_minor") <= 0)
    )
    currency_invalid = (
        F.col("currency").isNull()
        | F.col("_payment_currency").isNull()
        | (F.col("currency") != F.col("_payment_currency"))
    )
    success_totals = successful.groupBy(*keys).agg(
        F.sum(F.col("captured_amount_minor").cast("decimal(38,0)")).alias("_captured_total"),
        F.max(amount_invalid.cast("int")).alias("_invalid_capture"),
        F.max(currency_invalid.cast("int")).alias("_currency_mismatch"),
    )
    last_capture = latest(cap_latest, keys, ["event_time", "processor_event_time", "event_id"]).select(
        *keys, F.col("_status").alias("_last_capture_status"),
        F.coalesce(text_or_null("failure.processor_reason"), text_or_null("failure.code"),
                   text_or_null("failure.processor_code")).alias("_capture_failure"),
        F.col("event_time").alias("_last_capture_at"),
    )
    planned = expected.select(*keys).distinct().withColumn("_capture_expected", F.lit(True))

    # This is fulfillment status, not an inferred commercial order status.
    fulfillment = spark.read.table(f"{SILVER}.order_fulfillment")
    fulfillment = latest(
        fulfillment, ["merchant_id", "order_reference"],
        ["fulfillment_version", "event_time", "event_id"],
    ).select(
        "merchant_id", "order_reference",
        F.col("fulfillment_status").alias("order_status"),
        F.col("event_time").alias("_fulfillment_event_at"),
    )

    result = base.join(dates, keys, "left").join(request_dates, keys, "left").join(
        auth, keys, "left"
    ).join(success_totals, keys, "left").join(last_capture, keys, "left").join(
        planned, keys, "left"
    ).join(fulfillment, ["merchant_id", "order_reference"], "left")

    invalid_total = (F.coalesce(F.col("_invalid_capture"), F.lit(0)) == 1)
    mixed_currency = (F.coalesce(F.col("_currency_mismatch"), F.lit(0)) == 1)
    result = result.withColumn(
        "captured_amount_minor",
        F.when(invalid_total | mixed_currency, F.lit(None).cast("decimal(38,0)"))
        .otherwise(F.coalesce("_captured_total", F.lit(0).cast("decimal(38,0)"))),
    ).withColumn("requested_amount_minor", F.col("requested_amount_minor").cast("decimal(38,0)"))

    captured = F.col("captured_amount_minor")
    requested = F.col("requested_amount_minor")
    result = result.withColumn(
        "capture_status",
        F.when(mixed_currency, "currency_mismatch")
        .when(invalid_total, "invalid_capture_data")
        .when((captured > 0) & (requested > 0) & (captured < requested), "partially_captured")
        .when((captured > 0) & requested.isNotNull() & (captured > requested), "over_captured")
        .when(captured > 0, "succeeded")
        .when(F.col("_last_capture_status").isNotNull(), F.col("_last_capture_status"))
        .when(F.col("_capture_expected"), "pending")
        .otherwise("not_expected"),
    )

    capture_failed = (
        F.col("_capture_failure").isNotNull()
        & (F.col("_last_capture_status") != "succeeded")
    )
    return result.select(
        "payment_id", "order_reference", "merchant_id",
        F.coalesce("_auth_processor", "processor").alias("processor"),
        "requested_amount_minor", "captured_amount_minor", "currency",
        F.coalesce("Authorization_status", F.lit("not_observed")).alias("Authorization_status"),
        "capture_status",
        F.lit("not_evaluated").alias("settlement_status"),
        F.lit("not_evaluated").alias("payout_status"),
        F.when(mixed_currency, F.lit("Successful capture currency does not match payment currency"))
        .when(invalid_total, F.lit("Successful capture has missing ID or invalid amount"))
        .when(capture_failed, F.col("_capture_failure"))
        .otherwise(F.col("_auth_failure")).alias("failure_reason"),
        F.greatest("_last_event_at", "_fulfillment_event_at").alias("updated_at"),
        F.coalesce("order_status", F.lit("not_observed")).alias("order_status"),
        F.to_date(F.coalesce("_first_request_at", "_first_event_at")).alias("payment_date"),
    )
