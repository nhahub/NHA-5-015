from pyspark import pipelines as dp
from pyspark.sql.dataframe import DataFrame
from pyspark.sql.functions import col
from pyspark.sql import functions as F


@dp.table(
    name="paylensdeltalake.silver.capture_expected",
    comment="Validated capture_expected events",
)
def capture_expected() -> DataFrame:
    return (
        spark.readStream.table("capture_expected_validated")
        .filter(F.size(col("violations_array")) == 0)
        .withWatermark("event_time", "10 minutes")
        .dropDuplicates(["event_id", "event_time"])
        .drop("violations_array", "paylens_payload")
    )
