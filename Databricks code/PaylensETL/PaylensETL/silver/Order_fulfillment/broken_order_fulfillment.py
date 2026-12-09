from pyspark import pipelines as dp
from pyspark.sql.dataframe import DataFrame
from pyspark.sql.functions import col
from pyspark.sql import functions as F


@dp.table(
    name="paylensdeltalake.silver.order_fulfillment_broken",
    comment="Rejected order_fulfillment_updated events with validation reasons",
)
def broken_order_fulfillment() -> DataFrame:
    return (
        spark.readStream.table("order_fulfillment_validated")
        .filter(F.size(col("violations_array")) > 0)
    )
