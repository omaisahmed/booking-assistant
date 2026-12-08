# Booking and Ordering Assistant

A chat assistant for a barbershop, restaurant or clinic, with a web demo, an owner dashboard and a
WhatsApp Business Platform webhook.

## Design
The model only *proposes*. Code validates the service, price, hours and capacity, writes the summary,
and saves only after the customer replies YES. Unclear cases are handed to a person.

## Run
    pip install -r requirements-dev.txt python-dotenv
    cp .env.example .env     # add your key and an admin password
    python -m uvicorn app.main:app --env-file .env
Chat: http://localhost:8000  Dashboard: http://localhost:8000/dashboard

## Test
    python -m pytest

## Change the business
Edit a file in businesses/ and set BUSINESS. All included businesses are made-up samples.

## Connect WhatsApp
1. Create an app in Meta for Developers, add WhatsApp, and start with the test number.
2. Fill the WHATSAPP_ values in .env.
3. Give Meta a public HTTPS callback URL ending in /webhook, with your verify token.
4. Subscribe to the `messages` field.
Check Meta's current policies and pricing before using it with real customers.

## Limitations
- SQLite on one server. It needs a persistent disk: bookings would be lost on serverless hosts such as Vercel
- Replies are processed while WhatsApp waits; use a job queue for real traffic
- The dashboard does not refresh by itself or notify staff of a new handoff
- A web visitor loses the chat if they refresh the page
- Cancelling in the dashboard does not tell the customer
- The dashboard password has no lockout: use a long, unique one
- One slow model reply delays other customers
- No reminders, payments, voice notes or customer self-cancellation
- The web chat has only a basic shared rate limit
- Real customer data needs consent, retention rules and security review, especially for clinics
