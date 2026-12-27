_users: list[dict] = []


def create_user(data: dict) -> tuple[int, dict]:
    """Handle POST /users. Returns the HTTP status and the JSON body."""
    user = {"id": len(_users) + 1, "name": data["name"], "email": data["email"]}
    _users.append(user)
    return 201, user
