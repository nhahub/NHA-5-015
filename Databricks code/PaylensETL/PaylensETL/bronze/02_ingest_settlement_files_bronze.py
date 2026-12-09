from pyspark import pipelines as dp
from pyspark.sql.dataframe import DataFrame
from pyspark.sql.functions import col
from pyspark.sql import functions as F


@dp.table(
    name="paylensdeltalake.bronze.raw_settlement_file",
    comment="Raw settlement data from the paylens App",
)
def raw_settlement_file() -> DataFrame:
    settlement_path = "abfss://batchfilesdl@bronzedl.dfs.core.windows.net/settlements/"

    return (
        spark.readStream.format("cloudFiles")
        .option("cloudFiles.format", "csv")
        .option("header", "true")
        .load(settlement_path)
        .withColumn(
            "source_file_name", F.col("_metadata.file_name")
        )  # distinguish between files in the same folder by adding the file name
        .withColumn("ingested_at", F.current_timestamp())
    )
