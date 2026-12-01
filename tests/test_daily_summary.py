"""GET /summary/daily: merchant-scoped, excludes reversed entries, integer paise."""
import pytest
from datetime import date

import backend.customer_service as customer_service
import backend.ledger as ledger
from backend.database import SCHEMA_SQL, get_db_connection, run_migrations
from backend.schemas import CustomerCreate

TODAY = date.today().isoformat()


@pytest.fixture
def db():
    conn = get_db_connection(":memory:")
    conn.executescript(SCHEMA_SQL)
    run_migrations(conn)
    conn.execute("INSERT OR IGNORE INTO users (user_id, phone, name, shop_name, status) VALUES (2, '9876500002', 'Second', 'Store', 'ACTIVE');")
    conn.commit()
    yield conn
    conn.close()


def mk(db, uid, name):
    db.current_user_id = uid
    return customer_service.create_customer(db, CustomerCreate(name=name)).customer_id


def test_totals_for_today_and_outstanding(db):
    a, b = mk(db, 1, "Ramesh"), mk(db, 1, "Suresh")
    db.current_user_id = 1
    ledger.record_credit(db, customer_id=a, amount_paise=34000)
    ledger.record_credit(db, customer_id=b, amount_paise=10000)
    ledger.record_payment(db, customer_id=b, amount_paise=10000)       # Suresh settled
    s = ledger.daily_summary(db, TODAY)
    assert (s["credit_paise"], s["payment_paise"], s["credit_count"], s["payment_count"]) == (44000, 10000, 2, 1)
    assert (s["outstanding_paise"], s["customers_owing"]) == (34000, 1)


def test_a_reversed_entry_does_not_count_for_the_day_or_the_outstanding(db):
    a = mk(db, 1, "Ramesh")
    db.current_user_id = 1
    tx = ledger.record_credit(db, customer_id=a, amount_paise=50000)
    tid = tx["transaction_id"] if isinstance(tx, dict) else tx.transaction_id
    ledger.reverse_transaction(db, tid)
    s = ledger.daily_summary(db, TODAY)
    assert (s["credit_paise"], s["payment_paise"], s["outstanding_paise"], s["customers_owing"]) == (0, 0, 0, 0)


def test_another_merchants_entries_are_never_included(db):
    a, c = mk(db, 1, "Ramesh"), mk(db, 2, "Other")
    db.current_user_id = 1; ledger.record_credit(db, customer_id=a, amount_paise=1000)
    db.current_user_id = 2; ledger.record_credit(db, customer_id=c, amount_paise=999999)
    db.current_user_id = 1
    assert ledger.daily_summary(db, TODAY)["credit_paise"] == 1000


def test_bad_date_and_missing_merchant_are_rejected(db):
    db.current_user_id = 1
    with pytest.raises(ValueError):
        ledger.daily_summary(db, "yesterday")
    db.current_user_id = None
    with pytest.raises(ValueError, match="Merchant user_id is required"):
        ledger.daily_summary(db, TODAY)
