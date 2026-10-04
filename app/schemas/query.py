# Longest valid domain name, since search also matches company domains.
MAX_SEARCH_LENGTH = 253

# Postgres text cannot hold a NUL byte, so it is refused up front rather than failing as a 500.
NO_NUL_PATTERN = r"^[^\x00]*$"

# Keeps (page - 1) * page_size far below the database's integer limit.
MAX_PAGE_NUMBER = 100_000
