import base64
import getpass
import requests
token = getpass.getpass("Paste SimpleFIN setup token (hidden): ").strip()
claim_url = base64.b64decode(token).decode()
resp = requests.post(claim_url, timeout=30)
resp.raise_for_status()
access_url = resp.text.strip()
with open(".env", "w") as f:
    f.write(f"SIMPLEFIN_ACCESS_URL={access_url}\n")
print("Done. Access URL saved to .env")
