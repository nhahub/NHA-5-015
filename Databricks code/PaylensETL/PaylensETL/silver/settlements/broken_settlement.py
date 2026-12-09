from pyspark import pipelines as dp
from pyspark.sql import DataFrame
from pyspark.sql import functions as F
from pyspark.sql.functions import col


@dp.materialized_view(
    name="paylensdeltalake.silver.settlement_broken",
    comment="Invalid and conflicting settlement rows with original values.",
)
def broken_settlement() -> DataFrame:
    return spark.read.table("settlement_validated").filter(
        F.size(col("violations_array")) > 0
    )
