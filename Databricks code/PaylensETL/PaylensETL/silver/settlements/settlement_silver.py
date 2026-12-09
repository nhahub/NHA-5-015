from pyspark import pipelines as dp
from pyspark.sql import DataFrame, Window
from pyspark.sql import functions as F
from pyspark.sql.functions import col


@dp.materialized_view(
    name="paylensdeltalake.silver.settlement",
    comment="Validated settlement entries, one row per entry per report version.",
)
def settlement_silver() -> DataFrame:
    valid = spark.read.table("settlement_validated").filter(
        F.size(col("violations_array")) == 0
    )
    entry_window = Window.partitionBy(
        "processor", "processor_account_id", "entry_id"
    )
    
    order = [
        col(name).desc_nulls_last()
        for name in ("ingested_at", "source_file_name")
        if name in valid.columns
    ]
    return (
        valid.withColumn(
            "_row_number",
            F.row_number().over(entry_window.orderBy(col("report_version").desc(), *order)),
        )
        .filter(col("_row_number") == 1)
        .drop("_row_number", "violations_array")
    )
