# PayLens

### Real-time merchant intelligence, payment tracking & financial reconciliation

![PayLens overview: payment events and financial files flow through Azure ingestion and Bronze, Silver and Gold layers into capture, payout and bank reconciliation. Power BI reporting is planned.](docs/assets/paylens-overview.png)

**A successful payment is only the beginning. PayLens connects what happened at checkout with what was settled, paid out, and recorded by the bank.**

PayLens is a DEPI Data Engineering graduation project that combines a Python desktop simulator with an Azure lakehouse. It generates payment events and financial reports, ingests streaming and batch data, separates valid records from data-quality exceptions, and builds analytical datasets across the payment lifecycle.

The repository includes the simulator, SQL reference-data scripts, Databricks pipeline sources, scenario workbooks, architecture diagrams, and project presentation. Power BI dashboards are the next reporting phase; a dashboard implementation is not included here.

## Contents

- [The problem](#the-problem)
- [What PayLens delivers](#what-paylens-delivers)
- [How it works](#how-it-works)
- [Architecture](#architecture)
- [The payment simulator](#the-payment-simulator)
- [Data quality and reconciliation](#data-quality-and-reconciliation)
- [Technology](#technology)
- [Repository layout](#repository-layout)
- [Run the simulator](#run-the-simulator)
- [Deploy the data pipeline](#deploy-the-data-pipeline)
- [Verification](#verification)
- [Current scope and next steps](#current-scope-and-next-steps)
- [Documentation](#documentation)
- [Team](#team)

## The problem

Payment operations produce evidence in different systems and at different times. An authorization approves a request; a capture records the payment; a settlement report introduces fees and adjustments; a payout transfers the balance; and a bank statement confirms the movement of funds.

These records can arrive late, repeat, conflict, or change through later versions. Refunds change the amount due to the merchant. Looking at one source alone leaves practical questions unanswered:

- Did a payment finish successfully after retries or partial captures?
- Did the processor report the captured amount in settlement?
- Were settlement entries allocated to a payout with the correct net amount?
- Does the bank entry match the payout's account, currency, reference, and amount?
- Which records need investigation because data is missing, invalid, or inconsistent?

## What PayLens delivers

- **A controllable source of payment data.** Workbook-driven scenarios, editable payloads, scheduled steps, concurrent normal traffic, and refund updates exercise the analytical pipeline.
- **Streaming and batch ingestion.** Azure Event Hubs carries JSON events; ADLS Gen2 receives settlement, payout, payout-allocation, and bank-statement CSV files.
- **Reference-aware validation.** Azure SQL supplies merchant, processor-account, customer, payment-method, payout-account, and terminal data, copied to Delta tables for validation and enrichment.
- **A layered lakehouse.** Bronze retains source data, Silver validates and separates records, and Gold connects operational and financial evidence.
- **Three stages of reconciliation.** Capture to settlement, settlement to payout, and payout to bank each produce explicit statuses for follow-up.

## How it works

1. **Prepare reference data.** Create and seed the six SQL tables, then copy them into the Databricks `reference` schema.
2. **Generate payment activity.** Select a test case or start the normal stream in the desktop app. The application publishes events to Event Hubs and records send outcomes in local daily history files.
3. **Generate financial evidence.** Create settlements from successful captures and refunds, then generate payouts and allocations, followed by bank statements. The GUI uploads changed reports to Azure storage.
4. **Ingest into Bronze.** Databricks reads Event Hubs through its Kafka endpoint and uses Auto Loader for financial CSV files.
5. **Validate in Silver.** Parse event schemas, check required fields and references, record violation reasons, and publish clean and rejected datasets. Apply event deduplication and report-specific version selection.
6. **Connect records in Gold.** Build payment, authorization, capture, and fulfillment facts, then reconcile captures, settlements, payouts, and bank entries.

## Architecture

```mermaid
flowchart LR
    SIM[Python / PySide6 simulator]
    SQL[(Azure SQL reference data)]
    EH[Azure Event Hubs]
    FILES[Financial CSV reports]
    ADLS[ADLS Gen2]

    SIM -->|JSON payment events| EH
    SIM -->|Generate reports| FILES
    FILES -->|Azure CLI identity| ADLS
    SQL -->|Lookups| SIM

    subgraph DB[Azure Databricks / Delta Lake]
        REF[(Reference tables)]
        BR[Bronze: raw events and files]
        VAL[Silver: schema and business validation]
        CLEAN[Clean records]
        BAD[Rejected records and violation reasons]
        GOLD[Gold: payment facts and reconciliation]
        BR --> VAL
        VAL --> CLEAN
        VAL --> BAD
        REF --> VAL
        CLEAN --> GOLD
        REF --> GOLD
    end

    SQL -->|JDBC snapshot| REF
    EH -->|Kafka endpoint| BR
    ADLS -->|Auto Loader| BR
    GOLD -.-> BI[Planned: Power BI analytics]
```

The pipeline combines streaming tables with materialized views. Payment events arrive continuously; financial reports and reference snapshots follow their own refresh cadence. The simulator's successful-send log confirms publishing to Event Hubs, while downstream processing must be checked in Databricks.

The editable [ingestion diagram](Draws/Ingestion%20flow.drawio) contains additional infrastructure detail. The opening infographic is also available as an [editable SVG](docs/assets/paylens-overview.svg).

## The payment simulator

![PayLens desktop simulator showing the workbook-backed test-case catalog.](docs/assets/paylens-simulator.png)

*Test-case catalog captured in the project presentation. The app also provides Event Stack, Batch Files, Event History, and Settings pages.*

### Scenarios and event publishing

The PySide6 application loads its scenario catalog from `Transactions_TestCases.xlsx`. Selecting a case prepares its payloads in a background worker, using the chosen merchant and online or POS terminal context. Users can edit payload JSON and step timings before publishing.

The six event families cover authorization requests, authorization responses, capture expectations, capture results, order fulfillment, and refund updates. The normal stream runs overlapping payment cases and adds delivered fulfillment updates after capture responses. Manual stack execution remains available during streaming.

Each active execution owns its Event Hubs producer. Stop prevents new stream cases; already-started cases finish their remaining steps. Closing the application waits for active sends and pending history writes. Daily JSON history records actual send outcomes, and refund versions are retained in `refund_history.json`.

### Financial reports

Use the Batch Files actions in this order:

1. **Generate settlement:** extract successful captures and successful refund updates from history, then write settlement entries using SQL account information. Refund entries reduce the amount payable.
2. **Generate payout:** create payout snapshots and allocations linking settlement entries to payouts.
3. **Generate bank statement:** create bank entries for sent payouts, including credits or debits according to the signed transfer amount.

Each GUI action saves and uploads its changed reports. Failed uploads retain retry markers for a later attempt. The generated data is synthetic and does not execute payments or bank transfers.

For extraction rules, checkpoints, settlement calendars, refund linking, and upload behavior, see the [batch-generation guide](python_paylens_GUI_%28Faker%20tool%29/BatchFilesCreation/README.md). A separate [historical backfill tool](python_paylens_GUI_%28Faker%20tool%29/BatchFilesCreation/Old%20events%20creation/README.md) can publish historical scenarios and resume interrupted runs; its report upload is manual.

## Data quality and reconciliation

### Bronze: preserve incoming evidence

Streaming ingestion retains the event payload alongside Kafka topic, partition, offset, and message timestamp. Financial ingestion reads four report types and adds source-file and ingestion metadata. These records provide the source for subsequent parsing and validation.

### Silver: validate before analysis

Validators check event structure, required identifiers, amounts, currencies, allowed statuses, and relevant SQL-backed references. Validation results include a `violations_array`; clean and rejected outputs make failures inspectable.

The six clean event streams apply a **10-minute event-time watermark** and deduplicate on **`event_id` plus `event_time`**. This is bounded streaming deduplication: an event with a changed timestamp is a different key, and the watermark is not an unlimited lateness guarantee. Financial datasets use their own business keys, report versions, and timestamps to select records.

### Gold: turn records into business datasets

The Gold source folder contains eight datasets:

- **`fact_authorization_attempt`** — authorization activity at attempt level.
- **`fact_capture`** — capture activity and its associated identifiers and outcomes.
- **`fact_order_fulfillment`** — fulfillment information for payment and order analysis.
- **`fact_payment`** — payment-level information combining authorization, capture, and fulfillment evidence, including partial and excess capture states.
- **`capture_ledger`** — successful capture evidence eligible for settlement, enriched with processor-account settlement rules and expected dates. Selected records with nonblocking validation issues can also enter this ledger.
- **`fact_capture_reconciliation`** — captured amounts against processor settlement entries, with statuses such as `matched`, `unsettled`, `unmatched_settlement`, `currency_mismatch`, and `amount_mismatch`.
- **`fact_payout_reconciliation`** — settlement-batch net amounts against allocations and payout snapshots, highlighting unallocated batches, missing payouts, split payouts, currency or amount mismatches, and payout states.
- **`bank_statement_reconciliation`** — one-to-one payout and bank matching using merchant and transfer reference, with checks for account, currency, amount, payout state, and arrival timing. Ambiguous references remain visible for review.

For example, a captured payment can be present in the capture ledger while remaining `unsettled` until its processor entry arrives. A sent payout can remain pending bank arrival or become overdue. These are separate stages of evidence with separate reconciliation results.

## Technology

- **Python, PySide6 / Qt Widgets:** desktop workflows, background workers, event generation, and reporting.
- **pandas and openpyxl:** scenario-workbook reading and tabular data handling.
- **Azure SQL Database and pyodbc:** operational reference data and simulator lookups.
- **Azure Event Hubs:** partitioned payment-event publishing; Databricks consumes through the Kafka-compatible endpoint.
- **Azure Blob Storage / ADLS Gen2:** financial report landing zone.
- **Azure Databricks, PySpark, and Lakeflow Spark Declarative Pipelines:** ingestion, validation, enrichment, and reconciliation through `pyspark.pipelines`.
- **Delta Lake and Unity Catalog:** managed analytical tables, catalog schemas, service credentials, and external storage access.
- **Azure Identity and Azure CLI:** identity-based report uploads.
- **Power BI:** planned reporting and dashboard layer.

## Repository layout

```text
paylens/
├── README.md
├── docs/
│   ├── Presentation paylens.pptx
│   ├── Steps of project creation.docx
│   └── assets/                         # README infographic and simulator image
├── Draws/
│   └── Ingestion flow.drawio
├── Azure settings pictures/            # Infrastructure setup screenshots
├── SQL queries/
│   ├── PayLens_Create_Seed_Tables.sql
│   ├── PayLens_Random_Seed_Data.sql
│   └── data_modeling.sql.txt
├── Test_cases/                         # Scenario workbooks and descriptions
├── Databricks code/PaylensETL/PaylensETL/
│   ├── SQL_to_Delta_Lake.py
│   ├── create external location for batch files.sql
│   ├── bronze/                         # Events and four financial file sources
│   ├── silver/                         # Validators, clean and rejected outputs
│   └── gold/                           # Eight analytical datasets
└── python_paylens_GUI_(Faker tool)/
    ├── main.py
    ├── config.py
    ├── requirements.txt
    ├── Transactions_TestCases.xlsx
    ├── paylens_ui/                      # Desktop pages and workers
    ├── Transaction_TestCases/           # Workbook reader and case runner
    ├── Transactions_tests/              # Event payload generators
    ├── BatchFilesCreation/              # Reports, upload logic and backfill
    ├── history/                        # Local event and refund journals
    ├── tests/
    └── utils/                          # Event Hubs, SQL and shared helpers
```

## Run the simulator

### 1. Install the application

Use Python 3.11 or newer. From the repository root in PowerShell:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r ".\python_paylens_GUI_(Faker tool)\requirements.txt"
.\.venv\Scripts\python.exe ".\python_paylens_GUI_(Faker tool)\main.py"
```

The UI can open and display the scenario catalog without a cloud connection. Preparing SQL-backed scenarios, publishing events, and uploading reports require the corresponding services. Install a SQL Server ODBC driver compatible with the driver named in your connection string.

### 2. Prepare SQL reference data

Create an Azure SQL or SQL Server database, then run these scripts against it in order:

1. [`PayLens_Create_Seed_Tables.sql`](SQL%20queries/PayLens_Create_Seed_Tables.sql)
2. [`PayLens_Random_Seed_Data.sql`](SQL%20queries/PayLens_Random_Seed_Data.sql)

The supplied seed contains five merchants, 200 customers, 278 payment methods, eight payout accounts, five processor accounts, and 25 POS terminals. These counts describe the seed fixture, rather than a live deployment. The seed preserves existing records and guards against rerunning the same merchant fixture. Existing databases must satisfy the schema assumptions documented at the top of the scripts.

The GUI merchant selector currently uses IDs **21–25**. Check that these IDs match the merchants in your database and adapt the selector for a fresh database whose identity values differ.

### 3. Configure local credentials

Create `.env` inside `python_paylens_GUI_(Faker tool)` with your own values:

```dotenv
SQL_CONNECTION_STRING="Driver={ODBC Driver 18 for SQL Server};Server=tcp:<server>.database.windows.net,1433;Database=<database>;Uid=<user>;Pwd=<password>;Encrypt=yes;TrustServerCertificate=no;"
EVENTHUB_CONNECTION_STRING="Endpoint=sb://<namespace>.servicebus.windows.net/;SharedAccessKeyName=<send-policy>;SharedAccessKey=<key>"
```

Environment variables take precedence over `.env`. Keep credentials local; `.env` is ignored by Git. The current sender explicitly targets **`transactionevents`**, so the connection string and Event Hub must agree with that destination. The send policy needs permission to publish.

### 4. Enable report uploads

Sign in using the Azure CLI:

```powershell
az login
```

The signed-in identity needs **Storage Blob Data Contributor** access to the report destination. The uploader currently targets storage account **`bronzedl`**, container **`batchfilesdl`**, with `settlements/`, `payouts/`, `payout_allocations/`, and `bank_statements/` folders. Update `BatchFilesCreation/report_uploads.py` when deploying to your own storage account.

### 5. Exercise a complete journey

Open **Test Cases**, choose a merchant and terminal context in **Event Stack**, then select a baseline successful-payment case. Inspect its payloads, send the stack, and review the send outcomes in **Event History**. Generate settlement, payout, and bank-statement reports in sequence, then inspect the corresponding Databricks datasets after the pipeline updates.

The [simulator guide](python_paylens_GUI_%28Faker%20tool%29/README.md) explains worker behavior, editing, streaming, history, and refund flows in more detail. Some older component documentation still uses the previous `python_paylens_GUI` folder name; use the current folder shown above.

## Deploy the data pipeline

The Databricks code runs inside an Azure Databricks environment with Lakeflow pipeline support, Unity Catalog, and access to Azure SQL, Event Hubs, and ADLS Gen2. It is not a standalone local Spark application.

1. **Prepare the catalog.** Create `paylensdeltalake` and its `reference`, `bronze`, `silver`, and `gold` schemas, or consistently change the qualified names in the source.
2. **Load reference tables.** Configure SQL networking and the `paylens` secret scope with `sql-user` and `sql-password`. Import and run `SQL_to_Delta_Lake.py` after adapting its JDBC server and database to your environment.
3. **Enable Event Hubs consumption.** Give the Databricks access identity **Azure Event Hubs Data Receiver** access and configure the service credential used by the Bronze event source. The checked-in source uses `access_paylens_eventhubs`, namespace `TransactionEventsStreaming`, and topic `transactionevents`.
4. **Enable storage access.** Configure the Databricks storage identity, storage credential, and external location. The supplied SQL uses `access_daily_batch_files` and the `abfss://batchfilesdl@bronzedl.dfs.core.windows.net/` location. Apply storage permissions to match the reader's access requirements.
5. **Configure a Lakeflow pipeline.** Add the Bronze, Silver, and Gold source files and choose a compatible runtime. Some intermediate views and table reads use unqualified names; align the pipeline's default catalog and schema with those dependencies before running it.
6. **Run and inspect.** Check pipeline progress, rejected records and their violation arrays, and Gold reconciliation results. Confirm source connectivity and reference-table contents before evaluating business outcomes.

Infrastructure names in the repository describe the project environment and need adapting for another deployment. The presentation and setup screenshots provide a walkthrough; the repository does not include a complete infrastructure-as-code deployment.

## Verification

From the repository root, run the simulator's local test suites:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s ".\python_paylens_GUI_(Faker tool)\tests" -p "test_*.py" -v
.\.venv\Scripts\python.exe -m unittest discover -s ".\python_paylens_GUI_(Faker tool)\BatchFilesCreation" -t ".\python_paylens_GUI_(Faker tool)" -p "test_*.py" -v
```

The suites exercise scenario preparation, payload generation, stack and stream execution, Event Hubs client ownership, history, refunds, batch extraction, report generation, and upload behavior using test fixtures and mocks. Scenario workbooks also describe expected downstream business outcomes. A scenario's expected result or an Event Hubs send acknowledgement does not by itself verify that Databricks produced the expected result.

Cloud integration requires a configured Azure environment and inspection of the resulting Delta tables. This README makes no claim about a current live deployment, measured processing latency, or a newly completed end-to-end test run.

## Current scope and next steps

**Implemented in source:** desktop simulation, workbook-driven scenarios, streaming event publishing, local history, refunds, financial report generation and upload, SQL reference data, Bronze and Silver pipelines, and Gold payment and reconciliation datasets.

**Next phase:** Power BI data modeling, dashboards, and business analysis, as identified in the presentation. Deployment automation and repeatable cloud integration checks would also make the project easier to reproduce.

The current financial simulation uses documented calendar and payout assumptions. Public holidays are not modeled in batch settlement-date calculation. Bank reconciliation requires comparable account identifiers and flags debit entries for review. Capture reconciliation currently converts minor units using a factor of 100, matching the EGP seed; additional currencies require reviewing their precision rules. The project provides explicit reconciliation checks rather than a trained fraud-detection model.

## Documentation

- [Project presentation](docs/Presentation%20paylens.pptx) — business context, architecture, simulator screenshots, validation examples, data modeling, and future plans.
- [Project setup notes](docs/Steps%20of%20project%20creation.docx) — resource creation, SQL access, credentials, and initial configuration.
- [Azure configuration screenshots](Azure%20settings%20pictures/) — roles, networking, Event Hubs, storage access, and pipeline setup.
- [Ingestion architecture](Draws/Ingestion%20flow.drawio) — editable system diagram.
- [SQL scripts and data-modeling notes](SQL%20queries/) — reference schema, synthetic seed data, and modeling material.
- [Scenario workbooks and descriptions](Test_cases/) — authorization and capture journeys with expected outcomes.
- [Desktop simulator guide](python_paylens_GUI_%28Faker%20tool%29/README.md) — UI workflows and execution details.
- [Batch-generation guide](python_paylens_GUI_%28Faker%20tool%29/BatchFilesCreation/README.md) — extraction, settlement, payouts, bank statements, and upload rules.
- [Infographic source](docs/assets/paylens-overview.svg) — editable vector version of the opening overview.

## Team

The project presentation credits:

- Eng. Alaa Hamdeen
- Ms. Aya Hesham
- Eng. Moustafa Hamdy
- Dr. Yomna Khaled

Developed as a graduation project for the **Digital Egypt Pioneers Initiative (DEPI), Data Engineering track**.
