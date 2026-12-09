from pyspark import pipelines as dp
from pyspark.sql import DataFrame, Window
from pyspark.sql import functions as F
from pyspark.sql.functions import col


@dp.materialized_view(name="paylensdeltalake.silver.payouts")
def payouts_silver() -> DataFrame:
    valid = spark.read.table("payouts_validated").filter(
        F.size(col("violations_array")) == 0
    )
    entry_window = Window.partitionBy(
        "processor",
        "processor_account_id",
        "payout_id",
        "updated_at",
    ).orderBy(
        col("ingested_at").desc_nulls_last(),
        col("source_file_name").desc_nulls_last(),
        col("report_id").desc(),
    )

    return (
        valid.withColumn("_row_number", F.row_number().over(entry_window))
        .filter(col("_row_number") == 1)
        .drop("_row_number", "violations_array")
    )
