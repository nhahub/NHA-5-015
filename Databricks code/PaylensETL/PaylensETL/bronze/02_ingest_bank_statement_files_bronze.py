from pyspark import pipelines as dp
from pyspark.sql.dataframe import DataFrame
from pyspark.sql.functions import col
from pyspark.sql import functions as F


@dp.table(
    name="paylensdeltalake.bronze.raw_bank_statements_file",
    comment="Raw bank_statements data or from the paylens App",
)
def raw_bank_statements_file() -> DataFrame:
    bank_statements_path = "abfss://batchfilesdl@bronzedl.dfs.core.windows.net/bank_statements/"

    return (
        spark.readStream.format("cloudFiles")
        .option("cloudFiles.format", "csv")
        .option("header", "true")
        .load(bank_statements_path)
        .withColumn(
            "source_file_name", F.col("_metadata.file_name")
        )  # distinguish between files in the same folder by adding the file name
        .withColumn("ingested_at", F.current_timestamp())
    )
