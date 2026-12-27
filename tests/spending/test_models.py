from sqlalchemy import inspect


def test_all_tables_created(engine):
    inspector = inspect(engine)
    table_names = set(inspector.get_table_names())
    expected = {
        "snapshots",
        "holdings",
        "institution_portals",
        "cash_details",
        "credit_card_details",
        "loan_details",
        "asset_details",
        "imports",
        "transactions",
        "merchant_cache",
        "transaction_corrections",
        "link_suggestion_dismissals",
        "recurring_dismissals",
        "transaction_duplicates",
        "alert_dismissals",
        "categories",
        "budget_entries",
        "budget_entry_versions",
        "balance_history",
        "price_cache",
        "users",
        "auth_settings",
    }
    assert expected == table_names


def test_transactions_has_normalized_merchant(engine):
    inspector = inspect(engine)
    columns = {col["name"] for col in inspector.get_columns("transactions")}
    assert "normalized_merchant" in columns
    assert "raw_description" in columns
    assert "fingerprint" in columns
