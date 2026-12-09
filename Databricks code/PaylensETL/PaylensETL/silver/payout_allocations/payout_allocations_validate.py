from pyspark import pipelines as dp
from pyspark.sql import DataFrame
from pyspark.sql import functions as F
from pyspark.sql.functions import col


RAW_TABLE = "paylensdeltalake.bronze.raw_payout_allocations_file"
PAYOUTS_TABLE = "paylensdeltalake.silver.payouts"
SETTLEMENT_TABLE = "paylensdeltalake.silver.settlement"

ALLOCATIONS_SCHEMA = {
    "allocation_id": "string",
    "processor": "string",
    "processor_account_id": "string",
    "payout_id": "string",
    "entry_id": "string",
    "merchant_id": "string",
    "currency": "string",
    "allocated_net_amount": "decimal(18,2)",
    "allocation_source": "string",
    "created_at": "timestamp",
}
ACCOUNT_KEY = ["processor", "processor_account_id"]


def reference_identity(table_name, id_column, currency_column, prefix):
    # Snapshots of the same payout/entry must not multiply an allocation.
    identities = spark.read.table(table_name).select(
        *ACCOUNT_KEY,
        id_column,
        "merchant_id",
        F.upper(F.trim(col(currency_column))).alias("currency"),
    ).distinct()
    return identities.groupBy(*ACCOUNT_KEY, id_column).agg(
        F.count("*").alias(f"_{prefix}_count"),
        F.min("merchant_id").alias(f"_{prefix}_merchant"),
        F.min("currency").alias(f"_{prefix}_currency"),
    )


def reference_violations(id_column, prefix):
    count = col(f"_{prefix}_count")
    key_present = (
        col("processor").isNotNull()
        & col("processor_account_id").isNotNull()
        & col(id_column).isNotNull()
    )
    return [
        F.when(key_present & count.isNull(), f"{id_column} not found in processor account"),
        F.when(count > 1, f"conflicting merchant or currency in {prefix} reference"),
        F.when(
            (count == 1) & col("merchant_id").isNotNull()
            & ~col("merchant_id").eqNullSafe(col(f"_{prefix}_merchant")),
            f"merchant_id does not match {prefix}",
        ),
        F.when(
            (count == 1) & col("currency").isNotNull()
            & ~col("currency").eqNullSafe(col(f"_{prefix}_currency")),
            f"currency does not match {prefix}",
        ),
    ]


@dp.temporary_view(
    name="payout_allocations_validated",
    spark_conf={"spark.sql.session.timeZone": "UTC"},
)
def payout_allocations_validated() -> DataFrame:
    raw = spark.read.table(RAW_TABLE)
    metadata = {"source_file_name": "string", "ingested_at": "timestamp"}
    for name, data_type in {**ALLOCATIONS_SCHEMA, **metadata}.items():
        if name not in raw.columns:
            raw = raw.withColumn(name, F.lit(None).cast(data_type))

    parsed = raw.select(
        *(F.trim(col(name).cast("string")).alias(name) for name in ALLOCATIONS_SCHEMA),
        "source_file_name",
        F.expr("try_cast(ingested_at AS timestamp)").alias("ingested_at"),
    )

    normalized = []
    for name, data_type in ALLOCATIONS_SCHEMA.items():
        value = F.when(col(name) != "", col(name))
        if name in ("currency", "allocation_source"):
            value = F.upper(value)
        elif name == "allocated_net_amount":
            # Accept signed amounts and trailing zeros without rounding away real cents.
            exact_cents = col(name).rlike(r"^[+-]?(?:[0-9]+(?:\.[0-9]{0,2}0*)?|\.[0-9]{1,2}0*)$")
            value = F.when(exact_cents, F.expr(f"try_cast({name} AS {data_type})"))
        elif data_type == "timestamp":
            value = F.expr(f"try_cast({name} AS timestamp)")
        normalized.append(value.alias(name))

    parsed = parsed.select(*normalized, "source_file_name", "ingested_at")
    violations = [
        *(
            F.when(col(name).isNull(), f"{name} is missing")
            for name, data_type in ALLOCATIONS_SCHEMA.items() if data_type == "string"
        ),
        F.when(col("allocated_net_amount").isNull(), "allocated_net_amount is missing or invalid"),
        F.when(col("created_at").isNull(), "created_at is missing or invalid"),
        F.when(~col("currency").rlike("^[A-Z]{3}$"), "currency must be a three-letter code"),
        F.when(
            ~col("allocation_source").isin("PROVIDER", "DERIVED"),
            "allocation_source must be PROVIDER or DERIVED",
        ),
    ]
    parsed = parsed.withColumn("violations_array", F.array_compact(F.array(*violations)))

    conflicts = (
        parsed.filter(F.size("violations_array") == 0)
        .select(*ALLOCATIONS_SCHEMA)
        .distinct()
        .groupBy("allocation_id")
        .count()
        .filter(col("count") > 1)
        .select("allocation_id", F.lit(True).alias("_conflict"))
    )
    payouts = reference_identity(PAYOUTS_TABLE, "payout_id", "currency", "payout")
    entries = reference_identity(SETTLEMENT_TABLE, "entry_id", "settlement_currency", "settlement")
    checked = (
        parsed.join(conflicts, "allocation_id", "left")
        .join(payouts, [*ACCOUNT_KEY, "payout_id"], "left")
        .join(entries, [*ACCOUNT_KEY, "entry_id"], "left")
    )
    extra_violations = [
        F.when(col("_conflict"), "conflicting rows for the same allocation_id"),
        *reference_violations("payout_id", "payout"),
        *reference_violations("entry_id", "settlement"),
    ]
    return checked.select(
        *ALLOCATIONS_SCHEMA,
        "source_file_name",
        "ingested_at",
        F.concat(
            col("violations_array"), F.array_compact(F.array(*extra_violations))
        ).alias("violations_array"),
    )
