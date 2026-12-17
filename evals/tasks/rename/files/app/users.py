USERS = {1: "Ada", 2: "Lin"}


def fetch_user(user_id):
    return USERS.get(user_id)


def fetch_user_agent(headers):
    return headers.get("User-Agent", "unknown")
