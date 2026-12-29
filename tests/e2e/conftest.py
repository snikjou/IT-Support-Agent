def pytest_configure(config):
    # pytest's own tracebacks print function arguments, which here include tokens and passwords,
    # and the logs of a public repository are public.
    config.option.tbstyle = "native"
    config.option.showlocals = False
