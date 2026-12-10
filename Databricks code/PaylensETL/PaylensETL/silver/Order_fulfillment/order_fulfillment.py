from pyspark import pipelines as dp
from pyspark.sql.dataframe import DataFrame
from pyspark.sql.functions import col
from pyspark.sql import functions as F


@dp.table(
    name="paylensdeltalake.silver.order_fulfillment",
    comment="Validated order_fulfillment_updated events",
)
def order_fulfillment() -> DataFrame:
    return (
        spark.readStream.table("order_fulfillment_validated")
        .filter(F.size(col("violations_array")) == 0)
        .withWatermark("event_time", "10 minutes")
        .dropDuplicates(["event_id", "event_time"])
        .drop("violations_array", "paylens_payload")
    )
