-- Databricks notebook source
CREATE EXTERNAL LOCATION IF NOT EXISTS paylens_batch_files
URL 'abfss://batchfilesdl@bronzedl.dfs.core.windows.net/'
WITH (STORAGE CREDENTIAL `access_daily_batch_files`);

-- COMMAND ----------

-- MAGIC %python
-- MAGIC # test the ability to read a file from the Azure Data Lake Storage Gen2
-- MAGIC batch_root = (
-- MAGIC     "abfss://batchfilesdl@bronzedl.dfs.core.windows.net/settlements"
-- MAGIC )
-- MAGIC
-- MAGIC settlement_df = (
-- MAGIC     spark.read
-- MAGIC     .option("header", "true")
-- MAGIC     .csv(f"{batch_root}/settlement_entries_2026-12-02.csv")
-- MAGIC )
-- MAGIC
-- MAGIC display(settlement_df.limit(10))