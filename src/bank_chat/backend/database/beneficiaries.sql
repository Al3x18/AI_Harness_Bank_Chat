CREATE TABLE IF NOT EXISTS beneficiaries (
    customer_id TEXT NOT NULL REFERENCES customers(id),
    name TEXT NOT NULL CHECK (length(trim(name)) BETWEEN 2 AND 80),
    iban TEXT NOT NULL CHECK (length(iban) = 27),
    PRIMARY KEY (customer_id, iban)
)
