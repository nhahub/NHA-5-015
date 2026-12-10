from pyspark import pipelines as dp
from pyspark.sql import DataFrame
from pyspark.sql import functions as F


@dp.materialized_view(name="paylensdeltalake.silver.payout_allocations_broken")
def payout_allocations_broken() -> DataFrame:
    return spark.read.table("payout_allocations_validated").filter(
        F.size("violations_array") > 0
    )
