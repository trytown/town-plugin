"""Put on PYTHONPATH by `town-run`, so every Python process started under it records its AWS calls."""
try:
    import town_sdk
    town_sdk.install()
except Exception:
    pass
