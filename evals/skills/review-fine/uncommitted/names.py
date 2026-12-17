def initials(name):
    """The first letter of each word. Words may be separated by any white space."""
    return "".join(part[0] for part in name.split())
