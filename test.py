
import requests

BASE_URL = "https://despiteously-unfrightened-cameron.ngrok-free.dev"

# 1. Проверяем доступность FastAPI
response = requests.get(f"{BASE_URL}/")
print("SERVER:", response.status_code)
print(response.text)

# 2. Проверяем Webhook через публичный адрес
params = {
    "hub.mode": "subscribe",
    "hub.verify_token": "my_instagram_verify_2026",
    "hub.challenge": "123456"
}

response = requests.get(
    f"{BASE_URL}/webhook/instagram",
    params=params
)

print("\nWEBHOOK:", response.status_code)
print("RESPONSE:", response.text)
