# Databricks notebook source
jdbc_url = (
    "jdbc:sqlserver://paylens-server-2.database.windows.net:1433;"
    "databaseName=paylens;encrypt=true;trustServerCertificate=false;"
)

# COMMAND ----------

merchants = (
    spark.read.format("jdbc")
    .option("url", jdbc_url)
    .option("dbtable", "dbo.merchants")
    .option("user", dbutils.secrets.get(scope="paylens", key="sql-user"))
    .option("password", dbutils.secrets.get(scope="paylens", key="sql-password"))
    .load()
)

# COMMAND ----------

display(merchants)

# COMMAND ----------

# MAGIC %sql
# MAGIC CREATE CATALOG IF NOT EXISTS paylensDeltaLake;

# COMMAND ----------

# MAGIC %sql
# MAGIC CREATE SCHEMA IF NOT EXISTS paylensDeltaLake.reference;

# COMMAND ----------

merchants.write.format("delta").mode("overwrite").saveAsTable("paylensDeltaLake.reference.merchants")

# COMMAND ----------

customers = (
    spark.read.format("jdbc")
    .option("url", jdbc_url)
    .option("dbtable", "dbo.customers")
    .option("user", dbutils.secrets.get(scope="paylens", key="sql-user"))
    .option("password", dbutils.secrets.get(scope="paylens", key="sql-password"))
    .load()
)

customer_payment_methods = (
    spark.read.format("jdbc")
    .option("url", jdbc_url)
    .option("dbtable", "dbo.customer_payment_methods")
    .option("user", dbutils.secrets.get(scope="paylens", key="sql-user"))
    .option("password", dbutils.secrets.get(scope="paylens", key="sql-password"))
    .load()
)

merchant_payout_accounts = (
    spark.read.format("jdbc")
    .option("url", jdbc_url)
    .option("dbtable", "dbo.merchant_payout_accounts")
    .option("user", dbutils.secrets.get(scope="paylens", key="sql-user"))
    .option("password", dbutils.secrets.get(scope="paylens", key="sql-password"))
    .load()
)

merchant_processor_accounts = (
    spark.read.format("jdbc")
    .option("url", jdbc_url)
    .option("dbtable", "dbo.merchant_processor_accounts")
    .option("user", dbutils.secrets.get(scope="paylens", key="sql-user"))
    .option("password", dbutils.secrets.get(scope="paylens", key="sql-password"))
    .load()
)

terminal_machines = (
    spark.read.format("jdbc")
    .option("url", jdbc_url)
    .option("dbtable", "dbo.terminal_machines")
    .option("user", dbutils.secrets.get(scope="paylens", key="sql-user"))
    .option("password", dbutils.secrets.get(scope="paylens", key="sql-password"))
    .load()
)

customers.write.format("delta").mode("overwrite").saveAsTable("paylensDeltaLake.reference.customers")
customer_payment_methods.write.format("delta").mode("overwrite").saveAsTable("paylensDeltaLake.reference.customer_payment_methods")
merchant_payout_accounts.write.format("delta").mode("overwrite").saveAsTable("paylensDeltaLake.reference.merchant_payout_accounts")
merchant_processor_accounts.write.format("delta").mode("overwrite").saveAsTable("paylensDeltaLake.reference.merchant_processor_accounts")
terminal_machines.write.format("delta").mode("overwrite").saveAsTable("paylensDeltaLake.reference.terminal_machines")



# COMMAND ----------

# MAGIC %sql
# MAGIC Select * from paylensdeltalake.reference.customers

# COMMAND ----------

# MAGIC %sql
# MAGIC Select * from paylensdeltalake.reference.customer_payment_methods

# COMMAND ----------

# MAGIC %sql
# MAGIC Select * from paylensdeltalake.gold.capture_ledger

# COMMAND ----------

# MAGIC %sql
# MAGIC Select * from paylensdeltalake.silver.settlement

# COMMAND ----------

# MAGIC %sql
# MAGIC Select * from paylensdeltalake.silver.capture_res

# COMMAND ----------

# MAGIC %sql
# MAGIC SELECT
# MAGIC   (SELECT COUNT(*) FROM paylensdeltalake.gold.capture_ledger) AS captures,
# MAGIC   (SELECT COUNT(*) FROM paylensdeltalake.silver.settlement) AS settlements,
# MAGIC   (SELECT COUNT(*) FROM paylensdeltalake.gold.fact_capture_reconciliation) AS fact_rows;

# COMMAND ----------

# MAGIC %sql
# MAGIC select * from paylensdeltalake.gold.fact_payment

# COMMAND ----------

# MAGIC %sql
# MAGIC select * from paylensdeltalake.silver.broken_refund

# COMMAND ----------

