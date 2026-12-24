"""Two administrators who change one setting at the same time must not overwrite each other."""


def test_a_verification_minimum_changed_meanwhile_is_not_overwritten(env):
    admin = env.human("admin")
    path = f"/api/v1/integrations/{env.integration['id']}/decision-verification"
    seen = {"expected_minimum": "EMAIL_PIN", "reason": "Quarterly review"}
    raised = admin.put(path, json={"decision_verification_minimum": "EMAIL_PIN_PLUS_MFA", **seen})
    assert raised.status_code == 200, raised.text
    late = admin.put(path, json={"decision_verification_minimum": "EMAIL_PIN_PLUS_OTP", **seen})
    assert (late.status_code, late.json()["error"]["code"]) == (409, "SETTING_STALE")
    current = admin.get("/api/v1/integrations").json()[0]
    assert current["decision_verification_minimum"] == "EMAIL_PIN_PLUS_MFA"


def test_branding_changed_meanwhile_is_not_overwritten(env):
    admin = env.human("admin")
    saved = admin.get("/api/v1/notification-branding").json()
    seen = {"expected_brand_name": saved["brand_name"],
            "expected_sender_display_name": saved["sender_display_name"]}
    first = admin.put("/api/v1/notification-branding", json={
        "brand_name": "First", "sender_display_name": "First", **seen})
    assert first.status_code == 200, first.text
    late = admin.put("/api/v1/notification-branding", json={
        "brand_name": "Second", "sender_display_name": "Second", **seen})
    assert (late.status_code, late.json()["error"]["code"]) == (409, "SETTING_STALE")
    assert admin.get("/api/v1/notification-branding").json()["brand_name"] == "First"
