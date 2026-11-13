PRAGMA foreign_keys = ON;

CREATE TABLE customers (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL
);

CREATE TABLE fee_plans (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL
);

CREATE TABLE accounts (
    id TEXT PRIMARY KEY,
    customer_id TEXT NOT NULL UNIQUE REFERENCES customers(id),
    plan_id TEXT NOT NULL REFERENCES fee_plans(id),
    currency TEXT NOT NULL CHECK (currency = 'EUR'),
    balance_cents INTEGER NOT NULL CHECK (balance_cents >= 0),
    iban TEXT CHECK (length(iban) = 27)
);

CREATE UNIQUE INDEX accounts_by_iban ON accounts(iban);

CREATE TABLE fees (
    plan_id TEXT NOT NULL REFERENCES fee_plans(id),
    operation TEXT NOT NULL CHECK (operation IN ('atm', 'transfer')),
    network TEXT NOT NULL CHECK (network IN ('own', 'other', 'online')),
    valid_from TEXT NOT NULL,
    valid_until TEXT,
    amount_cents INTEGER NOT NULL CHECK (amount_cents >= 0),
    CHECK (valid_until IS NULL OR valid_until >= valid_from),
    PRIMARY KEY (plan_id, operation, network, valid_from)
);

CREATE TABLE bank_info (
    topic TEXT PRIMARY KEY,
    answer TEXT NOT NULL,
    updated_on TEXT NOT NULL,
    source TEXT NOT NULL
);

CREATE TABLE exchange_rates (
    base TEXT NOT NULL,
    quote TEXT NOT NULL CHECK (quote <> base),
    rate TEXT NOT NULL,
    effective_on TEXT NOT NULL,
    source TEXT NOT NULL,
    PRIMARY KEY (base, quote, effective_on)
);

CREATE TABLE transfers (
    reference TEXT PRIMARY KEY,
    account_id TEXT NOT NULL REFERENCES accounts(id),
    beneficiary TEXT NOT NULL,
    iban TEXT NOT NULL,
    amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
    fee_cents INTEGER NOT NULL CHECK (fee_cents >= 0),
    booked_at TEXT NOT NULL
);

CREATE TABLE movements (
    id INTEGER PRIMARY KEY,
    account_id TEXT NOT NULL REFERENCES accounts(id),
    transfer_reference TEXT UNIQUE REFERENCES transfers(reference),
    booked_at TEXT NOT NULL,
    description TEXT NOT NULL,
    amount_cents INTEGER NOT NULL CHECK (amount_cents <> 0)
);

CREATE INDEX movements_by_account ON movements(account_id, booked_at, id);
