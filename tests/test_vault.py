import json

import pytest

from social_pilot.provisioning import ProvisioningError, ProvisioningStore
from social_pilot.queue import Queue
from social_pilot.vault import OwnerVault, VaultError, generate_password, url_allowed_for_fill

PASS = "correct horse battery staple"
PROFILE = {
    "phone": "+21612345678",
    "address": {"full_name": "Test Owner", "street": "1 Example Street", "city": "Tunis",
                "region": "Tunis", "postal_code": "1000", "country": "tn"},
    "password_policy": {"mode": "generate", "length": 24, "symbols": True},
    "payment": {"brand": "visa", "last4": "4242", "exp_month": 12, "exp_year": 2030,
                "cardholder_name": "Test Owner"},
}


@pytest.fixture()
def vault(tmp_path):
    q = Queue(tmp_path)
    v = OwnerVault(q, passphrase=PASS)
    v.save_profile(PROFILE)
    return q, v


def test_ciphertext_only_and_no_secrets_in_export_or_audit(vault):
    q, v = vault
    password = v.password_for("instagram")
    with q.connect() as db:
        row = db.execute("SELECT salt,ciphertext FROM owner_vault").fetchone()
        audit = " ".join(r[0] for r in db.execute("SELECT detail FROM provisioning_audit"))
        dump = " ".join(str(r[0]) for r in db.execute(
            "SELECT group_concat(coalesce(value,'')) FROM profile"))
    blob = row["salt"] + row["ciphertext"]
    for secret in (PROFILE["phone"], "Example Street", password, "4242", PASS):
        assert secret not in blob
        assert secret not in audit
    exported = json.dumps(ProvisioningStore(q).export_state("owner@example.com"))
    for secret in (PROFILE["phone"], password, "vault"):
        assert secret not in exported
    assert password not in dump


def test_wrong_passphrase_fails_closed(vault):
    q, _ = vault
    with pytest.raises(VaultError):
        OwnerVault(q, passphrase="wrong passphrase value").unlock()
    with pytest.raises(VaultError):
        OwnerVault(q, passphrase="").unlock()


def test_unique_generated_passwords_policy_and_regeneration(vault):
    _, v = vault
    first = v.password_for("instagram")
    other = v.password_for("tiktok")
    assert first != other and len(first) == 24
    assert v.password_for("instagram") == first  # stable until regenerated
    regenerated = v.password_for("instagram", regenerate=True)
    assert regenerated != first
    assert len(generate_password(16, symbols=False)) == 16
    assert generate_password(16, symbols=False).isalnum()


def test_user_password_mode_encrypted(tmp_path):
    q = Queue(tmp_path)
    v = OwnerVault(q, passphrase=PASS)
    profile = {**PROFILE, "password_policy": {"mode": "user", "length": 20, "symbols": True},
               "user_password": "my-own-strong-password"}
    v.save_profile(profile)
    assert v.password_for("x") == "my-own-strong-password"
    with q.connect() as db:
        ciphertext = db.execute("SELECT ciphertext FROM owner_vault").fetchone()[0]
    assert "my-own-strong-password" not in ciphertext


def test_fill_requires_confirm_and_official_domain(vault):
    _, v = vault
    with pytest.raises(VaultError):
        v.fill_values("instagram", "https://www.instagram.com/accounts/emailsignup/", confirm=False)
    with pytest.raises(VaultError):
        v.fill_values("instagram", "https://evil.example.com/", confirm=True)
    with pytest.raises(VaultError):
        v.fill_values("instagram", "http://www.instagram.com/", confirm=True)
    values = v.fill_values("instagram", "https://www.instagram.com/accounts/emailsignup/",
                           confirm=True)
    assert values["phone"] == PROFILE["phone"] and values["password"]
    assert url_allowed_for_fill("youtube", "https://accounts.google.com/signup")
    assert not url_allowed_for_fill("tiktok", "https://www.instagram.com/")


def test_pan_and_cvv_rejected_everywhere(vault):
    q, v = vault
    for bad in ({**PROFILE, "payment": {"brand": "visa", "last4": "4242",
                                        "card_number": "4242 4242 4242 4242"}},
                {**PROFILE, "payment": {"cvv": "123"}},
                {**PROFILE, "address": {**PROFILE["address"], "street": "4242424242424242"}}):
        with pytest.raises(VaultError):
            v.save_profile(bad)
    with pytest.raises(ProvisioningError):
        ProvisioningStore(q).import_state(
            {"version": 1, "settings": {}, "accounts": [],
             "note": "4242 4242 4242 4242"}, owner="owner@example.com")


def test_validation_phone_last4_expiry(tmp_path):
    v = OwnerVault(Queue(tmp_path), passphrase=PASS)
    for bad in ({**PROFILE, "phone": "0612345678"},
                {**PROFILE, "payment": {**PROFILE["payment"], "last4": "42"}},
                {**PROFILE, "payment": {**PROFILE["payment"], "exp_month": 13}},
                {**PROFILE, "password_policy": {"mode": "generate", "length": 8}}):
        with pytest.raises(VaultError):
            v.save_profile(bad)


def test_reveal_confirm_lock_and_masked_status(vault):
    _, v = vault
    with pytest.raises(VaultError):
        v.reveal("reddit", confirm=False)
    revealed = v.reveal("reddit", confirm=True)
    assert revealed["password"] and revealed["auto_hide_seconds"] == 30
    status = v.status()
    assert status["profile"]["phone_masked"] != PROFILE["phone"]
    assert revealed["password"] not in json.dumps(status)
    v.lock()
    assert v.status()["unlocked"] is False
    assert v.unlock()["unlocked"] is True
    checkpoint = v.payment_checkpoint()
    assert checkpoint["last4"] == "4242" and "never" in checkpoint["instruction_en"]
