from pyspark import pipelines as dp
from pyspark.sql import DataFrame
from pyspark.sql import functions as F
from pyspark.sql.functions import col


BANK_STATEMENT_SCHEMA = {
    "statement_id": "string",
    "bank_id": "string",
    "bank_account_id": "string",
    "merchant_id": "string",
    "bank_entry_id": "string",
    "booking_date": "date",
    "value_date": "date",
    "currency": "string",
    "credit_amount": "decimal(18,2)",
    "debit_amount": "decimal(18,2)",
    "transfer_reference": "string",
    "description": "string",
    "balance_after": "decimal(18,2)",
}

ENTRY_KEY = [
    "bank_id",
    "bank_account_id",
    "bank_entry_id",
]


@dp.temporary_view(
    name="bank_statement_validated",
    spark_conf={"spark.sql.session.timeZone": "UTC"},
)
def bank_statement_validated() -> DataFrame:
    def present(name):
        return col(name).isNotNull() & (F.trim(col(name)) != "")

    raw = spark.read.table("paylensdeltalake.bronze.raw_bank_statements_file")

    metadata_types = {"source_file_name": "string", "ingested_at": "timestamp"}
    for name, data_type in {**BANK_STATEMENT_SCHEMA, **metadata_types}.items():
        if name not in raw.columns:
            raw = raw.withColumn(name, F.lit(None).cast(data_type))

    parsed = raw.select(
        *(F.trim(col(name).cast("string")).alias(name) for name in BANK_STATEMENT_SCHEMA),
        "source_file_name",
        F.expr("try_cast(ingested_at AS timestamp)").alias("ingested_at"),
    )

    optional_typed = ("value_date", "balance_after")
    normalized_columns = []
    invalid_optional_columns = []
    for name, data_type in BANK_STATEMENT_SCHEMA.items():
        cleaned = F.when(present(name), col(name))
        if name in ("currency",):
            cleaned = F.upper(cleaned)
        elif data_type != "string":
            cleaned = F.expr(f"try_cast({name} AS {data_type})")
        if name in optional_typed:
            invalid_optional_columns.append(
                (present(name) & cleaned.isNull()).alias(f"_invalid_{name}")
            )
        normalized_columns.append(cleaned.alias(name))

    parsed = parsed.select(
        *normalized_columns, *invalid_optional_columns, "source_file_name", "ingested_at"
    )

    merchants = (
        spark.read.table("paylensdeltalake.reference.merchants")
        .select(F.trim(col("merchant_id").cast("string")).alias("Merchant_IDs"))
        .distinct()
    )
    parsed = parsed.join(merchants, parsed.merchant_id == merchants.Merchant_IDs, "left")

    required_strings = (
        "statement_id",
        "bank_id",
        "bank_account_id",
        "merchant_id",
        "bank_entry_id",
        "currency",
    )
    required_typed = ("booking_date", "credit_amount", "debit_amount")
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
        F.when(col("credit_amount") < 0, "credit_amount must be non-negative"),
        F.when(col("debit_amount") < 0, "debit_amount must be non-negative"),
        F.when(
            (
                (col("credit_amount") > 0) & (col("debit_amount") > 0)
            ) | (
                (col("credit_amount") == 0) & (col("debit_amount") == 0)
            ),
            "exactly one of credit_amount and debit_amount must be positive",
        ),
        F.when(
            present("merchant_id") & col("Merchant_IDs").isNull(),
            "unknown merchant",
        ),
    ]

    validated = parsed.withColumn(
        "violations_array", F.array_compact(F.array(*violations))
    ).drop("Merchant_IDs", *(f"_invalid_{name}" for name in optional_typed))

    valid_rows = validated.filter(F.size(col("violations_array")) == 0)
    # The same entry may appear in more than one report or statement.
    comparison_columns = [
        name for name in BANK_STATEMENT_SCHEMA
        if name not in ("statement_id", "balance_after")
    ]
    conflicting_entries = (
        valid_rows
        .select(*comparison_columns)
        .distinct()
        .groupBy(*ENTRY_KEY)
        .agg(F.count("*").alias("distinct_row_count"))
        .filter(col("distinct_row_count") > 1)
    )

    return (
        validated
        .join(conflicting_entries, on=ENTRY_KEY, how="left")
        .withColumn(
            "violations_array",
            F.when(
                (F.size(col("violations_array")) == 0)
                & col("distinct_row_count").isNotNull(),
                F.array(F.lit("conflicting rows for the same bank entry")),
            ).otherwise(col("violations_array")),
        )
        .drop("distinct_row_count")
    )
