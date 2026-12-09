from pyspark import pipelines as dp
from pyspark.sql import DataFrame
from pyspark.sql import functions as F
from pyspark.sql.functions import col


SETTLEMENT_SCHEMA = {
    "report_id": "string",
    "report_version": "int",
    "entry_id": "string",
    "processor": "string",
    "processor_account_id": "string",
    "merchant_id": "string",
    "settlement_batch_id": "string",
    "entry_type": "string",
    "processor_payment_id": "string",
    "processor_capture_id": "string",
    "original_entry_id": "string",
    "event_time": "timestamp",
    "settlement_date": "date",
    "record_status": "string",
    "gross_amount": "decimal(28,8)",
    "transaction_currency": "string",
    "settlement_currency": "string",
    "fx_rate": "decimal(28,12)",
    "gross_settlement_amount": "decimal(28,8)",
    "fee_amount": "decimal(28,8)",
    "net_amount": "decimal(28,8)",
}

ENTRY_KEY = [
    "processor",
    "processor_account_id",
    "report_id",
    "report_version",
    "entry_id",
]


@dp.temporary_view(
    name="settlement_validated",
    spark_conf={"spark.sql.session.timeZone": "UTC"},
)
def settlement_validated() -> DataFrame:
    def present(name):
        return col(name).isNotNull() & (F.trim(col(name)) != "")

    raw = spark.read.table("paylensdeltalake.bronze.raw_settlement_file")

    for name in SETTLEMENT_SCHEMA:
        if name not in raw.columns:
            raw = raw.withColumn(name, F.lit(None).cast("string"))

    for name in ["source_file_name", "ingested_at"]:
        if name not in raw.columns:
            raw = raw.withColumn(name, F.lit(None).cast("string"))

    metadata = ["source_file_name", "ingested_at"]

    parsed = raw.select(
        *(F.trim(col(name).cast("string")).alias(name) for name in SETTLEMENT_SCHEMA),
        *metadata,
    )

    normalized_columns = []
    for name, data_type in SETTLEMENT_SCHEMA.items():
        cleaned = F.when(present(name), col(name))
        if name in ("transaction_currency", "settlement_currency","entry_type","record_status"):
            cleaned = F.upper(cleaned)
        elif data_type != "string":
            cleaned = F.expr(f"try_cast({name} AS {data_type})")
        normalized_columns.append(cleaned.alias(name))

    parsed = parsed.select(*normalized_columns, *metadata)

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
        "entry_id",
        "processor",
        "processor_account_id",
        "merchant_id",
        "settlement_batch_id",
        "entry_type",
        "record_status",
    )
    required_amounts = (
        "gross_amount",
        "gross_settlement_amount",
        "fee_amount",
        "net_amount",
    )
    currencies = ("transaction_currency", "settlement_currency")

    violations = [
        *(F.when(~present(name), f"{name} is missing") for name in required_strings),
        F.when(
            present("merchant_id")
            & present("processor")
            & present("processor_account_id")
            & col("Account_IDs").isNull(),
            "merchant, processor and processor_account_id combination not found",
        ),
        F.when(col("report_version").isNull(), "report_version is missing or invalid"),
        F.when(col("report_version") < 1, "report_version must be positive"),
        F.when(~col("entry_type").isin(["SALE", "REFUND"]) , "entry_type must be SALE or REFUND"),
        F.when(col("event_time").isNull(), "event_time is missing or invalid"),
        F.when(
            col("settlement_date").isNull(), "settlement_date is missing or invalid"
        ),
        *(
            F.when(
                ~present(name) | ~col(name).rlike("^[A-Z]{3}$"),
                f"{name} must be a three-letter currency code",
            )
            for name in currencies
        ),
        *(
            F.when(col(name).isNull(), f"{name} is missing or invalid")
            for name in required_amounts
        ),
        F.when(
            ( (col("transaction_currency") != col("settlement_currency")))
            & col("fx_rate").isNull(),
            "fx_rate is missing or invalid",
        ),
        F.when(col("fx_rate") <= 0, "fx_rate must be positive"),
    ]

    validated = parsed.withColumn(
        "violations_array", F.array_compact(F.array(*violations))
    ).drop("Merchant_IDs" , "Account_IDs", "Proc")

    # check for duplication.
    valid_rows = validated.filter(F.size(col("violations_array")) == 0)

    conflicting_entries = (
        valid_rows
        .groupBy(*ENTRY_KEY)
        .agg(
            F.countDistinct(
                F.struct(*(col(name) for name in SETTLEMENT_SCHEMA))
            ).alias("distinct_row_count")
        )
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
            F.array(F.lit("conflicting rows for the same settlement entry version")),
        ).otherwise(col("violations_array")),
    )
    .drop("distinct_row_count")
    )