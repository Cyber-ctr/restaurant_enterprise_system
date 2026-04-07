from datetime import datetime, date, timedelta
from functools import wraps
from uuid import uuid4

from flask import (
    Flask, render_template, request, redirect, url_for,
    flash, abort, jsonify
)
from flask_login import (
    LoginManager, login_user, logout_user, login_required, current_user
)
from werkzeug.security import generate_password_hash, check_password_hash

from config import Config
from models import (
    db, User, InventoryItem, Purchase, Sale, DishLog,
    Expense, Reminder, AuditLog
)

app = Flask(__name__)
app.config.from_object(Config)

db.init_app(app)

login_manager = LoginManager()
login_manager.login_view = "login"
login_manager.init_app(app)

ROLE_ORDER = ["secretary", "cook", "manager", "owner"]


def role_rank(role: str) -> int:
    try:
        return ROLE_ORDER.index(role)
    except ValueError:
        return -1


def now_is_work_hours() -> bool:
    hour = datetime.now().hour
    start = app.config["WORK_START_HOUR"]
    end = app.config["WORK_END_HOUR"]
    return start <= hour < end


def log_action(username: str, action: str) -> None:
    db.session.add(AuditLog(username=username, action=action))
    db.session.commit()


def role_required(*roles):
    def decorator(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            if not current_user.is_authenticated:
                return login_manager.unauthorized()
            if current_user.role not in roles:
                abort(403)
            return view(*args, **kwargs)
        return wrapped
    return decorator


@app.before_request
def mandatory_access_control():
    # Mandatory access control: active during working hours for auth users.
    protected_paths = {
        "dashboard", "inventory", "new_purchase", "sales", "new_sale",
        "cook", "reminders", "accounting", "forecast", "reports",
        "audit", "toggle_reminder"
    }
    if request.endpoint in protected_paths:
        if not now_is_work_hours():
            if current_user.is_authenticated:
                logout_user()
            abort(403)


@login_manager.user_loader
def load_user(user_id):
    return User.query.get(int(user_id))


@app.context_processor
def inject_globals():
    pending_reminders = Reminder.query.filter_by(status="pending").count()
    low_stock = InventoryItem.query.filter(
        InventoryItem.quantity <= InventoryItem.reorder_level
    ).count()
    return dict(
        pending_reminders=pending_reminders,
        low_stock=low_stock,
        current_year=datetime.now().year
    )


@app.route("/")
def index():
    if current_user.is_authenticated:
        return redirect(url_for("dashboard"))
    return redirect(url_for("login"))


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        if not now_is_work_hours():
            flash(
                "Access denied: only available during working hours.", "danger"
            )
            return render_template("login.html")

        username = request.form.get("username", "").strip().lower()
        password = request.form.get("password", "")

        user = User.query.filter_by(username=username, active=True).first()
        if user and check_password_hash(user.password_hash, password):
            login_user(user)
            log_action(user.username, "logged in")
            return redirect(url_for("dashboard"))

        flash("Invalid username or password.", "danger")

    return render_template("login.html")


@app.route("/logout")
@login_required
def logout():
    log_action(current_user.username, "logged out")
    logout_user()
    return redirect(url_for("login"))


@app.route("/dashboard")
@login_required
def dashboard():
    if current_user.role == "secretary":
        visible_cards = ["sales", "reminders"]
    elif current_user.role == "cook":
        visible_cards = ["cook", "sales"]
    elif current_user.role == "manager":
        visible_cards = [
            "inventory", "sales", "accounting", "forecast", "reminders"
        ]
    else:
        visible_cards = [
            "inventory", "sales", "accounting", "forecast",
            "reminders", "audit", "reports"
        ]
    stats = {
        "total_sales": db.session.query(
            db.func.coalesce(db.func.sum(Sale.total_amount), 0)
        ).scalar(),
        "total_expenses": db.session.query(
            db.func.coalesce(db.func.sum(Expense.amount), 0)
        ).scalar(),
        "inventory_items": InventoryItem.query.count(),
        "low_stock": InventoryItem.query.filter(
            InventoryItem.quantity <= InventoryItem.reorder_level
        ).count(),
        "pending_reminders": Reminder.query.filter_by(
            status="pending"
        ).count(),
        "dish_logs": DishLog.query.count(),
    }
    stats["profit"] = (
        float(stats["total_sales"]) - float(stats["total_expenses"])
    )
    return render_template(
        "dashboard.html", stats=stats, visible_cards=visible_cards
    )


@app.route("/inventory", methods=["GET", "POST"])
@login_required
@role_required("manager", "owner")
def inventory():
    if request.method == "POST":
        name = request.form["name"].strip()
        category = request.form["category"].strip() or "General"
        quantity = float(request.form["quantity"])
        unit = request.form["unit"].strip() or "pcs"
        unit_cost = float(request.form["unit_cost"])
        reorder_level = float(request.form["reorder_level"])

        item = InventoryItem.query.filter_by(name=name).first()
        if item:
            item.category = category
            item.quantity = quantity
            item.unit = unit
            item.unit_cost = unit_cost
            item.reorder_level = reorder_level
            action = f"updated inventory item {name}"
        else:
            item = InventoryItem(
                name=name, category=category, quantity=quantity, unit=unit,
                unit_cost=unit_cost, reorder_level=reorder_level
            )
            db.session.add(item)
            action = f"added inventory item {name}"

        db.session.commit()
        log_action(current_user.username, action)
        flash("Inventory saved successfully.", "success")
        return redirect(url_for("inventory"))

    items = InventoryItem.query.order_by(InventoryItem.name.asc()).all()
    return render_template("inventory.html", items=items)


@app.route("/purchase", methods=["POST"])
@login_required
@role_required("manager", "owner")
def new_purchase():
    item_name = request.form["item_name"].strip()
    supplier = request.form["supplier"].strip() or "Market"
    amount = float(request.form["amount"])
    note = request.form.get("note", "").strip()

    purchase = Purchase(
        item_name=item_name, supplier=supplier, amount=amount, note=note
    )
    db.session.add(purchase)

    # Optional inventory increment if item already exists
    inv = InventoryItem.query.filter_by(name=item_name).first()
    if inv:
        inv.quantity += float(request.form.get("quantity_added", 0) or 0)

    db.session.commit()
    log_action(
        current_user.username, f"recorded purchase for {item_name} ({amount})"
    )
    flash("Purchase recorded.", "success")
    return redirect(url_for("inventory"))


@app.route("/sales", methods=["GET", "POST"])
@login_required
def sales():
    if request.method == "POST":
        if current_user.role not in ["secretary", "manager", "owner"]:
            abort(403)
        dish_name = request.form["dish_name"].strip()
        quantity = float(request.form["quantity"])
        unit_price = float(request.form["unit_price"])
        total_amount = round(quantity * unit_price, 2)
        sale = Sale(
            reference=f"SAL-{uuid4().hex[:10].upper()}",
            dish_name=dish_name,
            quantity=quantity,
            unit_price=unit_price,
            total_amount=total_amount,
            served_by=current_user.username
        )
        db.session.add(sale)

        dishlog = DishLog(
            dish_name=dish_name, quantity_served=quantity,
            served_by=current_user.username
        )
        db.session.add(dishlog)

        db.session.commit()
        log_action(
            current_user.username,
            f"recorded sale for {dish_name} ({total_amount})"
        )
        flash("Sale recorded.", "success")
        return redirect(url_for("sales"))

    sales = Sale.query.order_by(Sale.sale_date.desc()).limit(100).all()
    return render_template("sales.html", sales=sales)


@app.route("/cook", methods=["GET", "POST"])
@login_required
@role_required("cook", "owner", "manager")
def cook():
    if request.method == "POST":
        dish_name = request.form["dish_name"].strip()
        quantity = float(request.form["quantity"])
        served_by = current_user.username
        log = DishLog(
            dish_name=dish_name, quantity_served=quantity, served_by=served_by
        )
        db.session.add(log)
        db.session.commit()
        log_action(current_user.username, f"logged cooked dish {dish_name}")
        flash("Dish log saved.", "success")
        return redirect(url_for("cook"))

    logs = DishLog.query.order_by(DishLog.log_date.desc()).limit(100).all()
    return render_template("cook.html", logs=logs)


@app.route("/accounting")
@login_required
@role_required("manager", "owner")
def accounting():
    sales_total = float(
        db.session.query(
            db.func.coalesce(db.func.sum(Sale.total_amount), 0)
        ).scalar()
    )
    expense_total = float(
        db.session.query(
            db.func.coalesce(db.func.sum(Expense.amount), 0)
        ).scalar()
    )
    purchase_total = float(
        db.session.query(
            db.func.coalesce(db.func.sum(Purchase.amount), 0)
        ).scalar()
    )
    profit = sales_total - expense_total - purchase_total
    expenses = Expense.query.order_by(
        Expense.expense_date.desc()
    ).limit(100).all()
    purchases = Purchase.query.order_by(
        Purchase.purchase_date.desc()
    ).limit(100).all()
    return render_template(
        "accounting.html",
        sales_total=sales_total,
        expense_total=expense_total,
        purchase_total=purchase_total,
        profit=profit,
        expenses=expenses,
        purchases=purchases
    )


@app.route("/expense", methods=["POST"])
@login_required
@role_required("manager", "owner")
def add_expense():
    category = request.form["category"].strip()
    description = request.form["description"].strip()
    amount = float(request.form["amount"])
    expense = Expense(
        category=category, description=description, amount=amount
    )
    db.session.add(expense)
    db.session.commit()
    log_action(
        current_user.username, f"recorded expense {description} ({amount})"
    )
    flash("Expense recorded.", "success")
    return redirect(url_for("accounting"))


@app.route("/reminders", methods=["GET", "POST"])
@login_required
@role_required("manager", "owner")
def reminders():
    if request.method == "POST":
        title = request.form["title"].strip()
        due_date = datetime.strptime(
            request.form["due_date"], "%Y-%m-%d"
        ).date()
        reminder_type = request.form["reminder_type"].strip()
        db.session.add(
            Reminder(
                title=title, due_date=due_date, reminder_type=reminder_type
            )
        )
        db.session.commit()
        log_action(current_user.username, f"created reminder {title}")
        flash("Reminder created.", "success")
        return redirect(url_for("reminders"))

    reminder_list = Reminder.query.order_by(Reminder.due_date.asc()).all()
    return render_template("reminders.html", reminders=reminder_list)


@app.route("/reminders/<int:reminder_id>/toggle", methods=["POST"])
@login_required
@role_required("manager", "owner")
def toggle_reminder(reminder_id):
    reminder = Reminder.query.get_or_404(reminder_id)
    reminder.status = "done" if reminder.status == "pending" else "pending"
    db.session.commit()
    log_action(
        current_user.username,
        f"toggled reminder {reminder.title} to {reminder.status}"
    )
    return redirect(url_for("reminders"))


@app.route("/forecast")
@login_required
@role_required("manager", "owner")
def forecast():
    sales = Sale.query.order_by(Sale.sale_date.asc()).all()
    series = [s.total_amount for s in sales]
    prediction = predict_next_30_days(series)
    recent_days = daily_sales_last_14_days()
    return render_template(
        "forecast.html", prediction=prediction, recent_days=recent_days
    )


@app.route("/reports")
@login_required
@role_required("owner")
def reports():
    return render_template("reports.html")


@app.route("/audit")
@login_required
@role_required("owner")
def audit():
    logs = AuditLog.query.order_by(AuditLog.created_at.desc()).limit(200).all()
    return render_template("audit.html", logs=logs)


@app.route("/api/kpis")
@login_required
@role_required("manager", "owner")
def api_kpis():
    sales_total = float(
        db.session.query(
            db.func.coalesce(db.func.sum(Sale.total_amount), 0)
        ).scalar()
    )
    expense_total = float(
        db.session.query(
            db.func.coalesce(db.func.sum(Expense.amount), 0)
        ).scalar()
    )
    inventory_count = InventoryItem.query.count()
    return jsonify({
        "sales_total": sales_total,
        "expense_total": expense_total,
        "profit": sales_total - expense_total,
        "inventory_count": inventory_count,
        "low_stock": InventoryItem.query.filter(
            InventoryItem.quantity <= InventoryItem.reorder_level
        ).count()
    })


def predict_next_30_days(series):
    if not series:
        return 0.0
    window = series[-7:] if len(series) >= 7 else series
    return round(sum(window) / len(window) * 30, 2)


def daily_sales_last_14_days():
    result = []
    end = date.today()
    start = end - timedelta(days=13)
    for i in range(14):
        day = start + timedelta(days=i)
        total = db.session.query(
            db.func.coalesce(db.func.sum(Sale.total_amount), 0)
        ).filter(
            db.func.date(Sale.sale_date) == day.isoformat()
        ).scalar()
        result.append({"date": day.isoformat(), "sales": float(total)})
    return result


def seed_admin():
    if User.query.count() == 0:
        users = [
            ("owner", "Owner123!", "owner"),
            ("manager", "Manager123!", "manager"),
            ("cook", "Cook123!", "cook"),
            ("secretary", "Secretary123!", "secretary"),
        ]
        for username, password, role in users:
            db.session.add(User(
                username=username,
                password_hash=generate_password_hash(password),
                role=role
            ))
        db.session.commit()

        db.session.add_all([
            InventoryItem(
                name="Rice", category="Grains", quantity=120,
                unit="kg", unit_cost=2.5, reorder_level=20
            ),
            InventoryItem(
                name="Tomato", category="Vegetables", quantity=30,
                unit="kg", unit_cost=1.8, reorder_level=10
            ),
            Reminder(
                title="Pay rent",
                due_date=date.today() + timedelta(days=5),
                reminder_type="rent"
            ),
            Reminder(
                title="Monthly bank payment",
                due_date=date.today() + timedelta(days=7),
                reminder_type="bank"
            ),
        ])
        db.session.commit()


if __name__ == "__main__":
    with app.app_context():
        db.create_all()
        seed_admin()
    app.run(debug=True)
