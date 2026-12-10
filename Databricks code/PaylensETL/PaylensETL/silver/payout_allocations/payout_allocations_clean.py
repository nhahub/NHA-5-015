from pyspark import pipelines as dp
from pyspark.sql import DataFrame, Window
from pyspark.sql import functions as F
from pyspark.sql.functions import col


@dp.materialized_view(name="paylensdeltalake.silver.payout_allocations_clean")
def payout_allocations_clean() -> DataFrame:
    valid = spark.read.table("payout_allocations_validated").filter(
        F.size("violations_array") == 0
    )
    # Business fields are identical for valid replays. Keep the latest provenance.
    copies = Window.partitionBy("allocation_id").orderBy(
        col("ingested_at").desc_nulls_last(),
        col("source_file_name").desc_nulls_last(),
    )
    return (
        valid.withColumn("_copy_number", F.row_number().over(copies))
        .filter(col("_copy_number") == 1)
        .drop("_copy_number", "violations_array")
    )
