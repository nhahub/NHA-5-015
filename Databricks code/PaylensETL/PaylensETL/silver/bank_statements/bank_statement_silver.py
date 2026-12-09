from pyspark import pipelines as dp
from pyspark.sql import DataFrame, Window
from pyspark.sql import functions as F
from pyspark.sql.functions import col


@dp.materialized_view(name="paylensdeltalake.silver.bank_statement")
def bank_statement_silver() -> DataFrame:
    valid = spark.read.table("bank_statement_validated").filter(
        F.size(col("violations_array")) == 0
    )
    entry_window = Window.partitionBy(
        "bank_id",
        "bank_account_id",
        "bank_entry_id",
    ).orderBy(
        col("ingested_at").desc_nulls_last(),
        col("source_file_name").desc_nulls_last(),
        col("statement_id").desc(),
    )

    return (
        valid.withColumn("_row_number", F.row_number().over(entry_window))
        .filter(col("_row_number") == 1)
        .drop("_row_number", "violations_array")
    )
