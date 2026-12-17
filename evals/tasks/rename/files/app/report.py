from app import users


def names(ids):
    return [users.fetch_user(i) for i in ids]
