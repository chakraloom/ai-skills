from users import create_user


def test_create_user():
    status, user = create_user({"name": "Ana", "email": "ana@example.com"})
    assert status == 201
    assert user["name"] == "Ana"
