from pyspark import pipelines as dp
from pyspark.sql import DataFrame
from pyspark.sql import functions as F
from pyspark.sql.functions import col


PAYOUTS_SCHEMA = {
    "report_id": "string",
    "processor": "string",
    "processor_account_id": "string",
    "payout_id": "string",
    "merchant_id": "string",
    "beneficiary_account_id": "string",
    "currency": "string",
    "payout_amount": "decimal(18,2)",
    "status": "string",
    "scheduled_at": "timestamp",
    "sent_at": "timestamp",
    "expected_arrival_date": "date",
    "bank_transfer_reference": "string",
    "updated_at": "timestamp",
    "failure_code": "string",
}

ENTRY_KEY = [
    "processor",
    "processor_account_id",
    "payout_id",
    "updated_at",
]


@dp.temporary_view(
    name="payouts_validated",
    spark_conf={"spark.sql.session.timeZone": "UTC"},
)
def payouts_validated() -> DataFrame:
    def present(name):
        return col(name).isNotNull() & (F.trim(col(name)) != "")

    raw = spark.read.table("paylensdeltalake.bronze.raw_payouts_file")

    metadata_types = {"source_file_name": "string", "ingested_at": "timestamp"}
    for name, data_type in {**PAYOUTS_SCHEMA, **metadata_types}.items():
        if name not in raw.columns:
            raw = raw.withColumn(name, F.lit(None).cast(data_type))

    parsed = raw.select(
        *(F.trim(col(name).cast("string")).alias(name) for name in PAYOUTS_SCHEMA),
        "source_file_name",
        F.expr("try_cast(ingested_at AS timestamp)").alias("ingested_at"),
    )

    optional_typed = ("scheduled_at", "sent_at", "expected_arrival_date")
    normalized_columns = []
    invalid_optional_columns = []
    for name, data_type in PAYOUTS_SCHEMA.items():
        cleaned = F.when(present(name), col(name))
        if name in ("currency", "status"):
            cleaned = F.upper(cleaned)
        elif data_type != "string":
            cleaned = F.expr(f"try_cast({name} AS {data_type})")
        if name in optional_typed:
            invalid_optional_columns.append(
                (present(name) & cleaned.isNull()).alias(f"_invalid_{name}")
            )
        normalized_columns.append(cleaned.alias(name))

    parsed = parsed.select(
        *normalized_columns,
        *invalid_optional_columns,
        "source_file_name",
        "ingested_at",
    )

    merchant_processor_accounts = (
        spark.read.table("paylensdeltalake.reference.merchant_processor_accounts")
        .select(
            F.trim(col("merchant_id").cast("string")).alias("Merchant_IDs"),
            F.trim(col("processor_account_id").cast("string")).alias("Account_IDs"),
            F.trim(col("processor").cast("string")).alias("Proc"),
        )
        .distinct()
    )
    parsed = parsed.join(
        merchant_processor_accounts,
        (parsed.merchant_id == merchant_processor_accounts.Merchant_IDs)
        & (parsed.processor_account_id == merchant_processor_accounts.Account_IDs)
        & (parsed.processor == merchant_processor_accounts.Proc),
        "left",
    )

    required_strings = (
        "report_id",
        "processor",
        "processor_account_id",
        "payout_id",
        "merchant_id",
        "beneficiary_account_id",
        "currency",
        "status",
    )
    required_typed = ("payout_amount", "updated_at")
    violations = [
        *(F.when(~present(name), f"{name} is missing") for name in required_strings),
        *(
            F.when(col(name).isNull(), f"{name} is missing or invalid")
            for name in required_typed
        ),
        *(
            F.when(col(f"_invalid_{name}"), f"{name} is invalid")
            for name in optional_typed
        ),
        F.when(
            present("currency") & ~col("currency").rlike("^[A-Z]{3}$"),
            "currency must be a three-letter code",
        ),
        F.when(
            present("status")
            & ~col("status").isin("SCHEDULED", "SENT", "FAILED", "RETURNED"),
            "status must be SCHEDULED, SENT, FAILED or RETURNED",
        ),
        F.when(col("payout_amount") <= 0, "payout_amount must be positive"),
        F.when(
            (col("status") == "SENT")
            & col("sent_at").isNull()
            & ~col("_invalid_sent_at"),
            "sent_at is required when status is SENT",
        ),
        *(
            F.when(
                (col("status") == "SCHEDULED")
                & col(name).isNull()
                & ~col(f"_invalid_{name}"),
                f"{name} is required when status is SCHEDULED",
            )
            for name in ("scheduled_at", "expected_arrival_date")
        ),
        F.when(
            (col("status") == "FAILED") & (col("sent_at").isNotNull()),
            "sent_at is not allowed when status is FAILED",
        ),
        F.when(
            (col("status") == "FAILED") & (col("failure_code").isNull()),
            "failure_code is required when status is FAILED",
        ),
        F.when(
            present("merchant_id")
            & present("processor")
            & present("processor_account_id")
            & col("Account_IDs").isNull(),
            "merchant, processor and processor_account_id combination not found",
        ),
    ]

    validated = parsed.withColumn(
        "violations_array", F.array_compact(F.array(*violations))
    ).drop(
        "Merchant_IDs",
        "Account_IDs",
        "Proc",
        *(f"_invalid_{name}" for name in optional_typed),
    )

    valid_rows = validated.filter(F.size(col("violations_array")) == 0)
    # The same entry may appear in more than one report or statement.
    comparison_columns = [name for name in PAYOUTS_SCHEMA if name != "report_id"]
    conflicting_entries = (
        valid_rows.select(*comparison_columns)
        .distinct()
        .groupBy(*ENTRY_KEY)
        .agg(F.count("*").alias("distinct_row_count"))
        .filter(col("distinct_row_count") > 1)
    )

    return (
        validated.join(conflicting_entries, on=ENTRY_KEY, how="left")
        .withColumn(
            "violations_array",
            F.when(
                (F.size(col("violations_array")) == 0)
                & col("distinct_row_count").isNotNull(),
                F.array(F.lit("conflicting rows for the same payout snapshot")),
            ).otherwise(col("violations_array")),
        )
        .drop("distinct_row_count")
    )
