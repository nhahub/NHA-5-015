from pyspark import pipelines as dp
from pyspark.sql import functions as F
from pyspark.sql.functions import col
from pyspark.sql.dataframe import DataFrame 

@dp.table(
name="paylensdeltalake.gold.capture_ledger"
,comment="This table contains the capture events that expected to will be settled from processor bank",
spark_conf={"spark.sql.session.timeZone": "UTC"},
)

def capture_ledger()->DataFrame:
  preventing_resons = [
    "event_id is missing",
    "payment_id is missing",
    "attempt_id is missing",
    "order_reference is missing",
    "merchant_id is missing",
    "unknown merchant",
    "processor is missing",
    "unknown processor",
    "currency is missing",
    "currency must be USD, EUR or EGP",
    "processor_capture_reference is missing",
    "captured_amount_minor must be positive for successful capture",
    "processor_event_time is invalid"
  ]

  ledger_columns = [
    "payment_id",
    "order_reference",
    "merchant_id",
    "processor",
    "processor_capture_reference",
    "attempt_id",
    "captured_amount_minor",
    "currency",
    "processor_event_time",
  ]

  cutoff_pattern = (
    r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]"
    r"(?::[0-5][0-9](?:[.][0-9]{1,9})?)?\z"
  )

  blocking_reasons = F.array(*[F.lit(r) for r in preventing_resons])
  capture_result_silver = spark.readStream.table("paylensdeltalake.silver.capture_res")

  succeeded_cap = (capture_result_silver.filter(col("status") == "succeeded").select(*ledger_columns))
  broken_capture_result_silver = spark.readStream.table("paylensdeltalake.silver.capture_res_broken")
  succeeded_broken_cap = (broken_capture_result_silver.filter(col("status") == "succeeded").filter(
      F.size(F.array_intersect(
          F.col("violations_array"),
          blocking_reasons
      )) == 0)
      .select(*ledger_columns)
      )
  cap_ledger = succeeded_cap.unionByName(succeeded_broken_cap)
  merchant_processor_accounts = (spark.read.table("paylensdeltalake.reference.merchant_processor_accounts").select(
      "merchant_id",
      "processor",
      "processor_account_id",
      "settlement_delay_days",
      "settlement_day_basis",
      "settlement_cutoff_time",
      "timezone"
  ).withColumn("settlement_cutoff_time" , F.trim(col("settlement_cutoff_time").cast("string"))))

  merchant_processor_accounts_validated = merchant_processor_accounts.filter(
      (F.col("merchant_id").isNotNull()) &
      (F.col("processor").isNotNull())&
      (F.col("processor_account_id").isNotNull()) &
      (F.col("settlement_delay_days").isNotNull()) &
      (F.col("settlement_day_basis").isNotNull()) &
      (F.col("settlement_cutoff_time").isNotNull())&
      (F.col("timezone").isNotNull())&
      (F.col("settlement_delay_days") >= 0)&
      (F.col("settlement_day_basis").isin(["business", "calendar"]))&
      (F.col("settlement_cutoff_time").rlike(cutoff_pattern)) 
  )

  cap_ledger = cap_ledger.join(merchant_processor_accounts_validated, on= ["merchant_id", "processor"], how="inner")
  
  local_ts = F.from_utc_timestamp(
      F.col("processor_event_time").cast("timestamp"),
      F.col("timezone"),
  )

  local_date = F.to_date(local_ts)
  
  cutoff_ts = F.to_timestamp(F.concat(
      local_date.cast("string"),
      F.lit(" "),
      F.col("settlement_cutoff_time").cast("string"),
  ))
  cycle_date = F.date_add(local_date, (local_ts > cutoff_ts).cast("int"))
  delay = F.col("settlement_delay_days").cast("int")


  cycle_day = F.dayofweek(cycle_date)
  business_start = F.date_add(
      cycle_date,
      F.when(cycle_day == 6, 2).when(cycle_day == 7, 1).otherwise(0),
  )

  day_index = F.dayofweek(business_start) - 1  
  weekend_days = 2 * F.floor((day_index + delay) / 5)
  business_date = F.date_add(business_start, (delay + weekend_days).cast("int"))

  cap_ledger = cap_ledger.withColumn(
      "expected_settlement_date",
      F.when(F.col("settlement_day_basis") == "business", business_date)
      .when(F.col("settlement_day_basis") == "calendar",
            F.date_add(cycle_date, delay)),
  ).drop("settlement_delay_days", "settlement_day_basis", "settlement_cutoff_time" , "timezone")

  return cap_ledger