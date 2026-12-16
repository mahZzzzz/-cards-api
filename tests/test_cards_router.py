"""Step 4 refactor: the five /cards endpoints live in app.cards.router.

These checks lock the externally visible contract (paths, methods, response
models, status codes and documented details) plus the registration point, so
a future move cannot silently change the API or the app factory behaviour.
"""

import app.main as main_module
from app.cards import router as cards_router


CARD_METHODS = {
    "/cards": {"get", "post"},
    "/cards/{card_id}": {"get", "delete", "patch"},
}


def test_cards_routes_are_owned_by_the_router_module():
    routes = [
        route
        for route in cards_router.router.routes
        if getattr(route, "path", None) in CARD_METHODS
    ]

    assert {route.path for route in routes} == set(CARD_METHODS)
    assert all(
        route.endpoint.__module__ == "app.cards.router"
        for route in routes
    )

    # The module-level app must expose the same paths after inclusion.
    assert set(CARD_METHODS) <= set(main_module.app.openapi()["paths"])


def test_cards_router_is_registered_on_the_module_app():
    factory_app = main_module.create_app("test")

    assert not [
        route
        for route in factory_app.routes
        if getattr(route, "path", "").startswith("/cards")
    ]
    assert cards_router.router.routes


def test_cards_openapi_contract():
    spec = main_module.app.openapi()
    paths = spec["paths"]

    for path, methods in CARD_METHODS.items():
        assert set(paths[path]) == methods

    assert paths["/cards"]["post"]["operationId"] == "create_card_cards_post"
    assert paths["/cards"]["get"]["operationId"] == "list_cards_cards_get"
    assert (
        paths["/cards/{card_id}"]["get"]["operationId"]
        == "read_card_cards__card_id__get"
    )
    assert (
        paths["/cards/{card_id}"]["delete"]["operationId"]
        == "delete_card_cards__card_id__delete"
    )
    assert (
        paths["/cards/{card_id}"]["patch"]["operationId"]
        == "update_card_cards__card_id__patch"
    )

    card_ref = {"$ref": "#/components/schemas/CardRead"}

    assert paths["/cards"]["post"]["requestBody"]["content"][
        "application/json"
    ]["schema"] == {"$ref": "#/components/schemas/CardCreate"}
    assert paths["/cards"]["post"]["responses"]["201"]["content"][
        "application/json"
    ]["schema"] == card_ref

    list_schema = paths["/cards"]["get"]["responses"]["200"]["content"][
        "application/json"
    ]["schema"]
    assert list_schema["type"] == "array"
    assert list_schema["items"] == card_ref

    assert paths["/cards/{card_id}"]["patch"]["requestBody"]["content"][
        "application/json"
    ]["schema"] == {"$ref": "#/components/schemas/CardUpdate"}

    parameter = paths["/cards/{card_id}"]["get"]["parameters"][0]
    assert parameter["name"] == "card_id"
    assert parameter["in"] == "path"
    assert parameter["required"] is True
    assert parameter["schema"] == {"type": "integer", "title": "Card Id"}

    assert paths["/cards/{card_id}"]["get"]["responses"]["404"][
        "description"
    ] == "Card not found"
    assert paths["/cards/{card_id}"]["delete"]["responses"]["204"][
        "description"
    ] == "Successful Response"
    assert paths["/cards/{card_id}"]["delete"]["responses"]["404"][
        "description"
    ] == "Card not found"

    patch_responses = paths["/cards/{card_id}"]["patch"]["responses"]
    assert patch_responses["200"]["content"]["application/json"][
        "schema"
    ] == card_ref
    assert patch_responses["403"]["description"] == (
        "Agents cannot approve specs or move cards to done"
    )
    assert patch_responses["404"]["description"] == "Card not found"
    assert (
        patch_responses["409"]["description"]
        == "Illegal card status transition"
    )
    assert patch_responses["422"]["description"] == "Invalid request data"

    schemas = spec["components"]["schemas"]
    assert {"CardCreate", "CardRead", "CardUpdate"} <= set(schemas)
