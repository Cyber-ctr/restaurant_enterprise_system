# Restaurant Enterprise Management System

## Demo accounts

- owner / Owner123!
- manager / Manager123!
- cook / Cook123!
- secretary / Secretary123!

## Features

- Role-based access control
- Mandatory working-hours access control
- Inventory and purchases
- Expense accounting
- Sales recording and daily kitchen logs
- Rent and bank payment reminders
- Audit trail
- Sales forecast dashboard

## Run locally

```bash
pip install -r requirements.txt
python app.py
```

Then open `http://127.0.0.1:5000/login`

## Notes

This is an enterprise starter system. For deployment, replace SQLite with PostgreSQL, move secrets to environment variables, and enable HTTPS.
