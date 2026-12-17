def greet(name, polite=False):
    """polite: for people one does not know."""
    return ("Good day, " if polite else "Hello ") + name
