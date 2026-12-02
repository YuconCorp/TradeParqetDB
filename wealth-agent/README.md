# Wealth Agent
Beleggingsdashboard (core-satellite 75/15/10) met DCA-voorstellen, rebalancing-signalen en risicometrics.
Voert nooit orders uit. Geen financieel advies.

## Lokaal starten
    pip install -r requirements.txt
    cp transactions.example.csv transactions.csv
    streamlit run dashboard.py

## Parqet koppelen (alleen lezen)
1. Maak een integratie op developer.parqet.com/console, scope `portfolio:read`.
2. Voeg redirect-URL toe (`http://localhost:8501`, later je online URL).
3. `cp .streamlit/secrets.toml.example .streamlit/secrets.toml` en vul je client-ID in.
4. Kies in de zijbalk "Parqet" en klik "Verbind met Parqet".
Alleen posities uit de goedgekeurde lijst (VWCE, MSFT, ASML, NVDA, AAPL, AMZN, BTC, ETH) worden gebruikt.
Aanname: portefeuillevaluta is EUR.

## Privacy
`transactions.csv` en `secrets.toml` staan in `.gitignore`. Houd de repo private zolang er persoonlijke data of instellingen in staan.
