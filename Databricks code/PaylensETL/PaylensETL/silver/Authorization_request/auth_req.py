from pyspark import pipelines as dp
from pyspark.sql.dataframe import DataFrame
from pyspark.sql.functions import col
from pyspark.sql import functions as F
from pyspark.sql import Window

@dp.table(
name="paylensdeltalake.silver.auth_req"
,comment="cleaned Authorization events stored in silver layer"
)

def auth_req() -> DataFrame:
  latest_event = Window.partitionBy("event_id").orderBy(col("event_time").desc())
  return (
      spark.readStream.table("auth_req_validated")
                .filter(F.size(col("violations_array")) == 0)
                .withWatermark("event_time", "10 minutes")
                .dropDuplicates(["event_id", "event_time"])
                .drop("violations_array")
  )