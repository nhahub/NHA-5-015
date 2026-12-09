from pyspark import pipelines as dp
from pyspark.sql.dataframe import DataFrame
from pyspark.sql.functions import col
from pyspark.sql import functions as F


@dp.table(
    name="paylensdeltalake.silver.capture_res_broken",
    comment="Rejected capture_result events with validation reasons",
)
def broken_capture_res() -> DataFrame:
    return (
        spark.readStream.table("capture_res_validated")
        .filter(F.size(col("violations_array")) > 0)
    )
