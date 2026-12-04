/*
    Run on the paylens database before PayLens_Random_Seed_Data.sql.
    This schema is reconstructed from the seed file's column lists and
    assumptions. It creates the six tables used by that file and adds POS
    terminals for PayLens demo merchants already present in the database.
*/

SET NOCOUNT ON;
SET XACT_ABORT ON;

BEGIN TRY
    BEGIN TRANSACTION;

    IF OBJECT_ID(N'dbo.merchants', N'U') IS NULL
    BEGIN
        CREATE TABLE dbo.merchants (
            merchant_id BIGINT IDENTITY(1, 1) NOT NULL CONSTRAINT PK_merchants PRIMARY KEY,
            business_name NVARCHAR(150) NOT NULL,
            legal_name NVARCHAR(200) NOT NULL,
            business_category NVARCHAR(100) NOT NULL,
            email NVARCHAR(254) NULL,
            phone_number NVARCHAR(32) NULL,
            country_code CHAR(2) NOT NULL,
            city NVARCHAR(100) NULL,
            status NVARCHAR(32) NOT NULL,
            created_at DATETIME2(3) NOT NULL CONSTRAINT DF_merchants_created_at DEFAULT (SYSUTCDATETIME()),
            updated_at DATETIME2(3) NULL
        );
    END;

    IF OBJECT_ID(N'dbo.merchant_processor_accounts', N'U') IS NULL
    BEGIN
        CREATE TABLE dbo.merchant_processor_accounts (
            merchant_id BIGINT NOT NULL,
            processor NVARCHAR(50) NOT NULL,
            processor_account_id NVARCHAR(128) NOT NULL,
            settlement_currency CHAR(3) NOT NULL,
            commission_rate_percent DECIMAL(7, 4) NOT NULL,
            fixed_fee_minor BIGINT NOT NULL,
            payout_frequency NVARCHAR(32) NOT NULL,
            settlement_delay_days INT NOT NULL,
            settlement_day_basis NVARCHAR(8) NOT NULL,
            settlement_cutoff_time NVARCHAR(18) NOT NULL,
            timezone NVARCHAR(64) NOT NULL,
            CONSTRAINT PK_merchant_processor_accounts PRIMARY KEY (processor, processor_account_id),
            CONSTRAINT UQ_merchant_processor_accounts_merchant_processor UNIQUE (merchant_id, processor),
            CONSTRAINT FK_merchant_processor_accounts_merchants FOREIGN KEY (merchant_id)
                REFERENCES dbo.merchants (merchant_id),
            CONSTRAINT CK_merchant_processor_accounts_settlement_delay CHECK (settlement_delay_days >= 0),
            CONSTRAINT CK_merchant_processor_accounts_day_basis CHECK (settlement_day_basis IN (N'calendar', N'business'))
        );
    END;

    IF OBJECT_ID(N'dbo.customers', N'U') IS NULL
    BEGIN
        CREATE TABLE dbo.customers (
            customer_id BIGINT IDENTITY(1, 1) NOT NULL CONSTRAINT PK_customers PRIMARY KEY,
            merchant_id BIGINT NOT NULL,
            firstName NVARCHAR(75) NULL,
            secondName NVARCHAR(75) NULL,
            email NVARCHAR(254) NULL,
            phone_number NVARCHAR(32) NULL,
            country_code CHAR(2) NOT NULL,
            city NVARCHAR(100) NULL,
            created_at DATETIME2(3) NOT NULL CONSTRAINT DF_customers_created_at DEFAULT (SYSUTCDATETIME()),
            updated_at DATETIME2(3) NULL,
            CONSTRAINT FK_customers_merchants FOREIGN KEY (merchant_id)
                REFERENCES dbo.merchants (merchant_id)
        );
    END;

    IF OBJECT_ID(N'dbo.customer_payment_methods', N'U') IS NULL
    BEGIN
        CREATE TABLE dbo.customer_payment_methods (
            payment_method_id BIGINT IDENTITY(1, 1) NOT NULL CONSTRAINT PK_customer_payment_methods PRIMARY KEY,
            customer_id BIGINT NOT NULL,
            processor_code NVARCHAR(50) NOT NULL,
            processor_account_reference NVARCHAR(128) NOT NULL,
            payment_token NVARCHAR(255) NOT NULL,
            card_brand NVARCHAR(32) NOT NULL,
            card_last4 CHAR(4) NOT NULL,
            limits_currency CHAR(3) NOT NULL,
            max_transaction_amount_minor BIGINT NOT NULL,
            max_daily_spend_minor BIGINT NOT NULL,
            require_3ds BIT NOT NULL,
            is_active BIT NOT NULL,
            created_at DATETIME2(3) NOT NULL
                CONSTRAINT DF_customer_payment_methods_created_at DEFAULT (SYSUTCDATETIME()),
            updated_at DATETIME2(3) NULL,
            CONSTRAINT FK_customer_payment_methods_customers FOREIGN KEY (customer_id)
                REFERENCES dbo.customers (customer_id)
        );
    END;

    IF OBJECT_ID(N'dbo.merchant_payout_accounts', N'U') IS NULL
    BEGIN
        CREATE TABLE dbo.merchant_payout_accounts (
            payout_account_id BIGINT IDENTITY(1, 1) NOT NULL CONSTRAINT PK_merchant_payout_accounts PRIMARY KEY,
            merchant_id BIGINT NOT NULL,
            account_holder_name NVARCHAR(200) NOT NULL,
            bank_name NVARCHAR(150) NOT NULL,
            bank_country_code CHAR(2) NOT NULL,
            account_number NVARCHAR(50) NOT NULL,
            iban NVARCHAR(34) NOT NULL,
            swift_code NVARCHAR(11) NULL,
            currency CHAR(3) NOT NULL,
            is_default BIT NOT NULL,
            is_active BIT NOT NULL,
            created_at DATETIME2(3) NOT NULL
                CONSTRAINT DF_merchant_payout_accounts_created_at DEFAULT (SYSUTCDATETIME()),
            updated_at DATETIME2(3) NULL,
            CONSTRAINT FK_merchant_payout_accounts_merchants FOREIGN KEY (merchant_id)
                REFERENCES dbo.merchants (merchant_id)
        );
    END;

    -- The test statement generator treats a NULL opening balance as zero.
    IF COL_LENGTH(N'dbo.merchant_payout_accounts', N'balance') IS NULL
        ALTER TABLE dbo.merchant_payout_accounts ADD balance DECIMAL(18, 2) NULL
            CONSTRAINT DF_merchant_payout_accounts_balance DEFAULT (0);

    IF OBJECT_ID(N'dbo.terminal_machines', N'U') IS NULL
    BEGIN
        CREATE TABLE dbo.terminal_machines (
            terminal_id   VARCHAR(64)   NOT NULL,
            merchant_id   BIGINT        NOT NULL,
            serial_number VARCHAR(80)   NULL,
            location_name NVARCHAR(120) NULL,
            is_active     BIT           NOT NULL DEFAULT (1),
            created_at    DATETIME2(3)  NOT NULL DEFAULT (SYSUTCDATETIME()),

            CONSTRAINT PK_terminal_machines PRIMARY KEY (terminal_id),
            CONSTRAINT FK_terminal_machines_merchants FOREIGN KEY (merchant_id)
                REFERENCES dbo.merchants (merchant_id)
        );
    END;

    IF NOT EXISTS (
        SELECT 1
        FROM sys.indexes
        WHERE object_id = OBJECT_ID(N'dbo.terminal_machines', N'U')
          AND name = N'IX_terminal_machines_merchant_id'
    )
    BEGIN
        CREATE INDEX IX_terminal_machines_merchant_id
            ON dbo.terminal_machines (merchant_id);
    END;

    INSERT INTO dbo.terminal_machines (terminal_id, merchant_id, serial_number, location_name)
    SELECT ids.terminal_id,
           m.merchant_id,
           CONCAT('SN-', m.merchant_id, '-', pos.device_no),
           CONCAT(N'Main Branch - POS ', pos.device_no)
    FROM dbo.merchants AS m
    CROSS JOIN (VALUES ('01'), ('02'), ('03'), ('04'), ('05')) AS pos(device_no)
    CROSS APPLY (VALUES (CONCAT('term_', m.merchant_id, '_', pos.device_no))) AS ids(terminal_id)
    WHERE m.business_name IN (
        N'Nile Electronics', N'Alex Fashion', N'Delta Market', N'Cairo Home', N'Red Sea Sports'
    )
      AND NOT EXISTS (
          SELECT 1
          FROM dbo.terminal_machines AS t WITH (UPDLOCK, HOLDLOCK)
          WHERE t.terminal_id = ids.terminal_id
      );

    COMMIT TRANSACTION;
END TRY
BEGIN CATCH
    IF XACT_STATE() <> 0
        ROLLBACK TRANSACTION;
    THROW;
END CATCH;
