from pyspark import pipelines as dp
from pyspark.sql.dataframe import DataFrame
from pyspark.sql.functions import col
from pyspark.sql import functions as F


@dp.table(
    name="paylensdeltalake.silver.capture_expected_broken",
    comment="Rejected capture_expected events with validation reasons",
)
def broken_capture_expected() -> DataFrame:
    return (
        spark.readStream.table("capture_expected_validated")
        .filter(F.size(col("violations_array")) > 0)
    )
