"""Identidad ficticia de plataforma compartida por las semillas de QA."""

ACTOR_PLATAFORMA = "plataforma.r2.qa"


def plataforma_qa_defaults(password):
    from django.contrib.auth.hashers import make_password

    return {
        "name": "Operador plataforma QA", "role": "operator", "email": f"{ACTOR_PLATAFORMA}@example.test",
        "active": True, "activated": True, "password": make_password(password),
    }
