# PaySplit API — `curl` Examples

All API endpoints accept and return `application/json` (except PDF receipt and CSV/PDF statement downloads).

```bash
export BASE_URL="http://127.0.0.1:8000/api/v1"
```

## 1. Register, Verify Email & Login
```bash
curl -s -X POST "$BASE_URL/auth/register" \
  -H "Content-Type: application/json" \
  -d '{"first_name":"Ada","last_name":"Okafor","email":"ada@example.com","password":"StrongPassword!2026","confirm_password":"StrongPassword!2026"}'

curl -s -X POST "$BASE_URL/auth/verify-email" \
  -H "Content-Type: application/json" \
  -d '{"email":"ada@example.com","code":"123456"}'

TOKEN=$(curl -s -X POST "$BASE_URL/auth/login" \
  -H "Content-Type: application/json" \
  -d '{"email":"ada@example.com","password":"StrongPassword!2026"}' | python3 -c "import sys,json; print(json.load(sys.stdin)['access_token'])")
```

## 2. Profile Onboarding & KYC Verification (Dojah)
```bash
curl -s -X PATCH "$BASE_URL/users/me/profile" \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"country":"NG","phone_number":"08012345678"}'

curl -s -X POST "$BASE_URL/kyc/verify" \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"verification_type":"NIN","identifier":"12345678901","selfie_image_base64":"data:image/jpeg;base64,..."}'
```

## 3. Salary Account, Wallets, Beneficiaries & Split Rules
```bash
curl -s -X POST "$BASE_URL/salary-account/provision" \
  -H "Authorization: Bearer $TOKEN"

WALLET_ID=$(curl -s -X POST "$BASE_URL/wallets" \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"name":"Emergency Savings","target_amount_kobo":50000000}' | python3 -c "import sys,json; print(json.load(sys.stdin)['id'])")

curl -s -X POST "$BASE_URL/splits/rules" \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d "{\"destination_type\":\"wallet\",\"wallet_id\":\"$WALLET_ID\",\"rule_type\":\"percentage\",\"percentage_bps\":2000,\"priority\":1,\"is_active\":true}"
```

## 4. Dashboard, Receipts, Statements & Admin Pay-In
```bash
curl -s "$BASE_URL/dashboard" -H "Authorization: Bearer $TOKEN"
curl -s "$BASE_URL/transactions" -H "Authorization: Bearer $TOKEN"
curl -s "$BASE_URL/statements?format=csv" -H "Authorization: Bearer $TOKEN" -o statement.csv
curl -s "$BASE_URL/statements?format=pdf" -H "Authorization: Bearer $TOKEN" -o statement.pdf
```
