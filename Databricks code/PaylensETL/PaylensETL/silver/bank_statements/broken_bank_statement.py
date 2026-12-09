from pyspark import pipelines as dp
from pyspark.sql import DataFrame
from pyspark.sql import functions as F
from pyspark.sql.functions import col


@dp.materialized_view(name="paylensdeltalake.silver.bank_statement_broken")
def broken_bank_statement() -> DataFrame:
    return spark.read.table("bank_statement_validated").filter(
        F.size(col("violations_array")) > 0
    )
