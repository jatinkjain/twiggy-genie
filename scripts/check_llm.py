"""Checks your AI setup step by step and tells you what is wrong.

Run from the project root:   python -m scripts.check_llm
"""
import json
import urllib.error
import urllib.request

from app.llm import LLMClient, LLMError

client = LLMClient()
print("Provider :", client.base_url)
print("Model    :", client.model)
print("API key  :", ("found (" + str(len(client.api_key)) + " characters)") if client.api_key else "NOT FOUND (put GROQ_API_KEY=... in .env)")
if not client.api_key:
    raise SystemExit(1)

# Step 1: can we reach the API with this key, and is the model on the list?
print("\n1) Asking the provider which models this key can use...")
request = urllib.request.Request(client.base_url + "/models",
                                 headers={"Authorization": "Bearer " + client.api_key,
                                          "User-Agent": client.USER_AGENT})
try:
    with urllib.request.urlopen(request, timeout=30) as response:
        ids = sorted(m["id"] for m in json.loads(response.read())["data"])
    print("   OK. The key works. Models available:", ", ".join(ids))
    if client.model in ids:
        print("   OK. Your model is on the list:", client.model)
    else:
        print("   PROBLEM: your model '" + client.model + "' is NOT on the list. Set LLM_MODEL in .env to one of the above.")
except urllib.error.HTTPError as error:
    print("   FAILED: HTTP", error.code, error.read().decode(errors="ignore")[:300])
except Exception as error:
    print("   FAILED:", error)

# Step 2: one tiny chat message
print("\n2) Sending one tiny message...")
try:
    reply = client.complete([{"role": "user", "content": "Say hi in three words."}], [])
    print("   OK. The model said:", reply["content"])
    print("   Tokens used:", client.usage)
except LLMError as error:
    print("   FAILED:", error)
