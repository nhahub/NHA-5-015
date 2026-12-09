from pyspark import pipelines as dp
from pyspark.sql import DataFrame
from pyspark.sql import functions as F
from pyspark.sql.functions import col


@dp.materialized_view(name="paylensdeltalake.silver.payouts_broken")
def broken_payouts() -> DataFrame:
    return spark.read.table("payouts_validated").filter(
        F.size(col("violations_array")) > 0
    )
