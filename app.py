from datetime import datetime, date, timedelta
from functools import wraps
from uuid import uuid4
import logging
import os

from flask import (
    Flask, render_template, request, redirect, url_for,
    flash, abort, jsonify
)
from flask_login import (
    LoginManager, login_user, logout_user, login_required, current_user
)
from werkzeug.security import generate_password_hash, check_password_hash
from flask_wtf.csrf import CSRFProtect
from sqlalchemy.exc import IntegrityError

from config import Config
from models import (
    db, User, InventoryItem, Purchase, Sale, DishLog,
    Expense, Reminder, AuditLog
)

# -------------------------
# App setup and extensions
# -------------------------
app = Flask(__name__)
app.config.from_object(Config)

# Session cookie hardening
app.config.update(
    SESSION_COOKIE_SECURE=True,
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax"
)

# Initialize DB and CSRF
db.init_app(app)
csrf = CSRFProtect(app)

# Login manager
login_manager = LoginManager()
login_manager.login_view = "login"
login_manager.init_app(app)

# Logging
logging.basicConfig(level=logging.INFO)
app.logger.setLevel(logging.INFO)

# Role ordering
ROLE_ORDER = ["secretary", "cook", "manager", "owner"]


# -------------------------
# Utilities
# -------------------------
def role_rank(role: str) -> int:
    try:
        return ROLE_ORDER.index(role)
    except ValueError:
        return -1


def now_is_work_hours() -> bool:
    """Return True if current hour is within configured work hours."""
    hour = datetime.now().hour
    start = app.config.get("WORK_START_HOUR", 8)
    end = app.config.get("WORK_END_HOUR", 18)
    return start <= hour < end


def safe_commit():
    """Commit DB transaction with rollback on failure and user-friendly logging."""
    try:
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        app.logger.exception("Database commit failed")
        flash("An internal error occurred. Please try again or contact admin.", "danger")
        raise


def log_action(username: str, action: str) -> None:
    """Add an audit log entry; failures are logged but do not break user flow."""
    try:
        db.session.add(AuditLog(username=username, action=action))
        db.session.commit()
    except Exception:
        db.session.rollback()
        app.logger.exception("Failed to write audit log")


def role_required(*roles):
    """Decorator to require one of the given roles for a view."""
    def decorator(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            if not current_user.is_authenticated:
                return login_manager.unauthorized()
            if current_user.role not in roles:
                # Log unauthorized attempt
                try:
                    log_action(current_user.username, f"unauthorized access attempt to {request.endpoint}")
                except Exception:
                    app.logger.warning("Could not log unauthorized attempt")
                abort(403)
            return view(*args, **kwargs)
        return wrapped
    return decorator


# -------------------------
# Error handlers
# -------------------------
@app.errorhandler(403)
def forbidden(e):
    return render_template("403.html"), 403


@app.errorhandler(404)
def not_found(e):
    return render_template("404.html"), 404


@app.errorhandler(500)
def server_error(e):
    return render_template("500.html"), 500


# -------------------------
# Request hooks
# -------------------------
@app.before_request
def mandatory_access_control():
    """
    Mandatory access control active during working hours.
    Non-owner/manager users are logged out if they attempt to access protected endpoints outside work hours.
    """
    protected_paths = {
        "dashboard", "inventory", "new_purchase", "sales", "new_sale",
        "cook", "reminders", "accounting", "forecast", "reports",
        "audit", "toggle_reminder"
    }
    endpoint = request.endpoint.split(".")[-1] if request.endpoint else None
    if endpoint in protected_paths:
        # If user not authenticated, normal login flow will handle it
        if current_user.is_authenticated:
            if not now_is_work_hours():
                # Allow owners and managers to bypass work-hour restriction
                if current_user.role not in ["owner", "manager"]:
                    logout_user()
                    abort(403)


# -------------------------
# Login loader and context
# -------------------------
@login_manager.user_loader
def load_user(user_id):
    try:
        user = User.query.get(int(user_id))
        return user if user and user.active else None
    except Exception:
        return None


@app.context_processor
def inject_globals():
    try:
        pending_reminders = Reminder.query.filter_by(status="pending").count()
        low_stock = InventoryItem.query.filter(
            InventoryItem.quantity <= InventoryItem.reorder_level
        ).count()
    except Exception:
        pending_reminders = 0
        low_stock = 0
    return dict(
        pending_reminders=pending_reminders,
        low_stock=low_stock,
        current_year=datetime.now().year,
        today=date.today()
    )



# -------------------------
# Routes
# -------------------------
@app.route("/")
def index():
    if current_user.is_authenticated:
        return redirect(url_for("dashboard"))
    return redirect(url_for("login"))


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        # Validate input
        username = request.form.get("username", "").strip().lower()
        password = request.form.get("password", "")

        if not username or not password:
            flash("Please provide both username and password.", "warning")
            return render_template("login.html")

        # Work hours check: allow owners/managers to login outside work hours
        if not now_is_work_hours():
            # If user is unknown yet, we still allow login attempt; the original app blocked before checking credentials.
            # We'll check credentials first, then enforce restriction based on role.
            user = User.query.filter_by(username=username, active=True).first()
            if user and user.role not in ["owner", "manager"]:
                flash("Access denied: only available during working hours.", "danger")
                return render_template("login.html")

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


# Dashboard
@app.route("/dashboard")
@login_required
def dashboard():
    # Role-based visible cards
    if current_user.role == "secretary":
        visible_cards = ["sales", "reminders"]
    elif current_user.role == "cook":
        visible_cards = ["cook", "sales"]
    elif current_user.role == "manager":
        visible_cards = ["inventory", "sales", "accounting", "forecast", "reminders"]
    else:
        visible_cards = ["inventory", "sales", "accounting", "forecast", "reminders", "audit", "reports"]

    try:
        total_sales = db.session.query(db.func.coalesce(db.func.sum(Sale.total_amount), 0)).scalar() or 0
        total_expenses = db.session.query(db.func.coalesce(db.func.sum(Expense.amount), 0)).scalar() or 0
        inventory_items = InventoryItem.query.count()
        low_stock = InventoryItem.query.filter(InventoryItem.quantity <= InventoryItem.reorder_level).count()
        pending_reminders = Reminder.query.filter_by(status="pending").count()
        dish_logs = DishLog.query.count()
    except Exception:
        app.logger.exception("Failed to fetch dashboard stats")
        total_sales = total_expenses = inventory_items = low_stock = pending_reminders = dish_logs = 0

    stats = {
        "total_sales": float(total_sales),
        "total_expenses": float(total_expenses),
        "inventory_items": inventory_items,
        "low_stock": low_stock,
        "pending_reminders": pending_reminders,
        "dish_logs": dish_logs,
    }
    stats["profit"] = float(stats["total_sales"]) - float(stats["total_expenses"])

    return render_template("dashboard.html", stats=stats, visible_cards=visible_cards)


# Inventory management
@app.route("/inventory", methods=["GET", "POST"])
@login_required
@role_required("manager", "owner")
def inventory():
    if request.method == "POST":
        # Basic validation
        name = request.form.get("name", "").strip()
        if not name:
            flash("Item name is required.", "warning")
            return redirect(url_for("inventory"))

        category = request.form.get("category", "").strip() or "General"
        unit = request.form.get("unit", "").strip() or "pcs"

        # Numeric fields with validation
        try:
            quantity = float(request.form.get("quantity", 0))
            unit_cost = float(request.form.get("unit_cost", 0))
            reorder_level = float(request.form.get("reorder_level", 0))
        except ValueError:
            flash("Quantity, unit cost and reorder level must be numeric.", "warning")
            return redirect(url_for("inventory"))

        if quantity < 0 or unit_cost < 0 or reorder_level < 0:
            flash("Numeric values cannot be negative.", "warning")
            return redirect(url_for("inventory"))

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

        try:
            safe_commit()
            log_action(current_user.username, action)
            flash("Inventory saved successfully.", "success")
        except Exception:
            # safe_commit already flashed and logged
            pass

        return redirect(url_for("inventory"))

    items = InventoryItem.query.order_by(InventoryItem.name.asc()).all()
    return render_template("inventory.html", items=items)


# New purchase
@app.route("/purchase", methods=["POST"])
@login_required
@role_required("manager", "owner")
def new_purchase():
    item_name = request.form.get("item_name", "").strip()
    if not item_name:
        flash("Item name is required.", "warning")
        return redirect(url_for("inventory"))

    supplier = request.form.get("supplier", "").strip() or "Market"
    note = request.form.get("note", "").strip()

    try:
        amount = float(request.form.get("amount", 0))
        quantity_added = float(request.form.get("quantity_added", 0) or 0)
    except ValueError:
        flash("Amount and quantity added must be numeric.", "warning")
        return redirect(url_for("inventory"))

    if amount < 0 or quantity_added < 0:
        flash("Amount and quantity cannot be negative.", "warning")
        return redirect(url_for("inventory"))

    purchase = Purchase(
        item_name=item_name, supplier=supplier, amount=amount, note=note
    )
    db.session.add(purchase)

    # Optional inventory increment if item already exists
    inv = InventoryItem.query.filter_by(name=item_name).first()
    if inv and quantity_added:
        inv.quantity += quantity_added
        # Optionally update unit_cost using weighted average if unit_cost provided
        try:
            unit_cost = request.form.get("unit_cost")
            if unit_cost is not None and unit_cost != "":
                unit_cost = float(unit_cost)
                if unit_cost >= 0:
                    # Weighted average: (existing_qty * existing_cost + added_qty * new_cost) / new_total_qty
                    total_qty = inv.quantity
                    if total_qty > 0:
                        prev_qty = total_qty - quantity_added
                        prev_cost = inv.unit_cost or 0
                        inv.unit_cost = ((prev_qty * prev_cost) + (quantity_added * unit_cost)) / total_qty
        except ValueError:
            # ignore unit_cost update if invalid
            pass

    try:
        safe_commit()
        log_action(current_user.username, f"recorded purchase for {item_name} ({amount})")
        flash("Purchase recorded.", "success")
    except Exception:
        pass

    return redirect(url_for("inventory"))


# Sales
@app.route("/sales", methods=["GET", "POST"])
@login_required
def sales():
    if request.method == "POST":
        if current_user.role not in ["secretary", "manager", "owner"]:
            abort(403)

        dish_name = request.form.get("dish_name", "").strip()
        if not dish_name:
            flash("Dish name is required.", "warning")
            return redirect(url_for("sales"))

        try:
            quantity = float(request.form.get("quantity", 0))
            unit_price = float(request.form.get("unit_price", 0))
        except ValueError:
            flash("Quantity and unit price must be numeric.", "warning")
            return redirect(url_for("sales"))

        if quantity <= 0 or unit_price < 0:
            flash("Quantity must be positive and unit price cannot be negative.", "warning")
            return redirect(url_for("sales"))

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

        try:
            safe_commit()
            log_action(current_user.username, f"recorded sale for {dish_name} ({total_amount})")
            flash("Sale recorded.", "success")
        except Exception:
            pass

        return redirect(url_for("sales"))

    sales_list = Sale.query.order_by(Sale.sale_date.desc()).limit(100).all()
    return render_template("sales.html", sales=sales_list)


# Cook logs
@app.route("/cook", methods=["GET", "POST"])
@login_required
@role_required("cook", "owner", "manager")
def cook():
    if request.method == "POST":
        dish_name = request.form.get("dish_name", "").strip()
        if not dish_name:
            flash("Dish name is required.", "warning")
            return redirect(url_for("cook"))

        try:
            quantity = float(request.form.get("quantity", 0))
        except ValueError:
            flash("Quantity must be numeric.", "warning")
            return redirect(url_for("cook"))

        if quantity <= 0:
            flash("Quantity must be positive.", "warning")
            return redirect(url_for("cook"))

        log = DishLog(
            dish_name=dish_name, quantity_served=quantity, served_by=current_user.username
        )
        db.session.add(log)
        try:
            safe_commit()
            log_action(current_user.username, f"logged cooked dish {dish_name}")
            flash("Dish log saved.", "success")
        except Exception:
            pass
        return redirect(url_for("cook"))

    logs = DishLog.query.order_by(DishLog.log_date.desc()).limit(100).all()
    return render_template("cook.html", logs=logs)


# Accounting
@app.route("/accounting")
@login_required
@role_required("manager", "owner")
def accounting():
    try:
        sales_total = float(db.session.query(db.func.coalesce(db.func.sum(Sale.total_amount), 0)).scalar() or 0)
        expense_total = float(db.session.query(db.func.coalesce(db.func.sum(Expense.amount), 0)).scalar() or 0)
        purchase_total = float(db.session.query(db.func.coalesce(db.func.sum(Purchase.amount), 0)).scalar() or 0)
        profit = sales_total - expense_total - purchase_total
        expenses = Expense.query.order_by(Expense.expense_date.desc()).limit(100).all()
        purchases = Purchase.query.order_by(Purchase.purchase_date.desc()).limit(100).all()
    except Exception:
        app.logger.exception("Failed to load accounting data")
        sales_total = expense_total = purchase_total = profit = 0
        expenses = purchases = []
    return render_template(
        "accounting.html",
        sales_total=sales_total,
        expense_total=expense_total,
        purchase_total=purchase_total,
        profit=profit,
        expenses=expenses,
        purchases=purchases
    )


# Add expense
@app.route("/expense", methods=["POST"])
@login_required
@role_required("manager", "owner")
def add_expense():
    category = request.form.get("category", "").strip()
    description = request.form.get("description", "").strip()
    if not category or not description:
        flash("Category and description are required.", "warning")
        return redirect(url_for("accounting"))

    try:
        amount = float(request.form.get("amount", 0))
    except ValueError:
        flash("Amount must be numeric.", "warning")
        return redirect(url_for("accounting"))

    if amount < 0:
        flash("Amount cannot be negative.", "warning")
        return redirect(url_for("accounting"))

    expense = Expense(category=category, description=description, amount=amount)
    db.session.add(expense)
    try:
        safe_commit()
        log_action(current_user.username, f"recorded expense {description} ({amount})")
        flash("Expense recorded.", "success")
    except Exception:
        pass
    return redirect(url_for("accounting"))


# Reminders
@app.route("/reminders", methods=["GET", "POST"])
@login_required
@role_required("manager", "owner")
def reminders():
    if request.method == "POST":
        title = request.form.get("title", "").strip()
        due_date_str = request.form.get("due_date", "").strip()
        reminder_type = request.form.get("reminder_type", "").strip()

        if not title or not due_date_str:
            flash("Title and due date are required.", "warning")
            return redirect(url_for("reminders"))

        try:
            due_date = datetime.strptime(due_date_str, "%Y-%m-%d").date()
        except ValueError:
            flash("Due date must be in YYYY-MM-DD format.", "warning")
            return redirect(url_for("reminders"))

        db.session.add(Reminder(title=title, due_date=due_date, reminder_type=reminder_type))
        try:
            safe_commit()
            log_action(current_user.username, f"created reminder {title}")
            flash("Reminder created.", "success")
        except Exception:
            pass
        return redirect(url_for("reminders"))

    reminder_list = Reminder.query.order_by(Reminder.due_date.asc()).all()
    return render_template("reminders.html", reminders=reminder_list)


@app.route("/reminders/<int:reminder_id>/toggle", methods=["POST"])
@login_required
@role_required("manager", "owner")
def toggle_reminder(reminder_id):
    reminder = Reminder.query.get_or_404(reminder_id)
    reminder.status = "done" if reminder.status == "pending" else "pending"
    try:
        safe_commit()
        log_action(current_user.username, f"toggled reminder {reminder.title} to {reminder.status}")
    except Exception:
        pass
    return redirect(url_for("reminders"))


# Forecast
@app.route("/forecast")
@login_required
@role_required("manager", "owner")
def forecast():
    sales = Sale.query.order_by(Sale.sale_date.asc()).all()
    series = [s.total_amount for s in sales]
    prediction = predict_next_30_days(series)
    recent_days = daily_sales_last_14_days()
    return render_template("forecast.html", prediction=prediction, recent_days=recent_days)


# Reports (owner only)
@app.route("/reports")
@login_required
@role_required("owner")
def reports():
    return render_template("reports.html")


# User management (owner only)
@app.route("/users", methods=["GET", "POST"])
@login_required
@role_required("owner")
def user_management():
    if request.method == "POST":
        username = request.form.get("username", "").strip().lower()
        password = request.form.get("password", "")
        confirm_password = request.form.get("confirm_password", "")
        role = request.form.get("role", "").strip()

        if not username or len(username) > 80:
            flash("Username is required and must be 80 characters or fewer.", "warning")
            return redirect(url_for("user_management"))
        if not username.replace("_", "").replace("-", "").replace(".", "").isalnum():
            flash("Username may only contain letters, numbers, periods, underscores and hyphens.", "warning")
            return redirect(url_for("user_management"))
        if role not in ROLE_ORDER:
            flash("Select a valid role.", "warning")
            return redirect(url_for("user_management"))
        if len(password) < 12:
            flash("Password must be at least 12 characters long.", "warning")
            return redirect(url_for("user_management"))
        if password != confirm_password:
            flash("Passwords do not match.", "warning")
            return redirect(url_for("user_management"))
        if User.query.filter_by(username=username).first():
            flash("That username is already in use.", "warning")
            return redirect(url_for("user_management"))

        db.session.add(User(
            username=username,
            password_hash=generate_password_hash(password),
            role=role,
            active=True
        ))
        try:
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            flash("That username is already in use.", "warning")
            return redirect(url_for("user_management"))

        log_action(current_user.username, f"created user {username} with role {role}")
        flash(f"User {username} was created.", "success")
        return redirect(url_for("user_management"))

    users = User.query.order_by(User.username.asc()).all()
    return render_template("users.html", users=users)


@app.route("/users/<int:user_id>/toggle", methods=["POST"])
@login_required
@role_required("owner")
def toggle_user(user_id):
    user = User.query.get_or_404(user_id)

    if user.id == current_user.id:
        flash("You cannot deactivate your own account.", "warning")
        return redirect(url_for("user_management"))

    if user.active and user.role == "owner":
        active_owners = User.query.filter_by(role="owner", active=True).count()
        if active_owners <= 1:
            flash("The last active owner account cannot be deactivated.", "warning")
            return redirect(url_for("user_management"))

    user.active = not user.active
    safe_commit()
    log_action(
        current_user.username,
        f"{'activated' if user.active else 'deactivated'} user {user.username}"
    )
    flash(f"User {user.username} was {'activated' if user.active else 'deactivated'}.", "success")
    return redirect(url_for("user_management"))


# Audit logs (owner only)
@app.route("/audit")
@login_required
@role_required("owner")
def audit():
    logs = AuditLog.query.order_by(AuditLog.created_at.desc()).limit(200).all()
    return render_template("audit.html", logs=logs)


# API KPIs
@app.route("/api/kpis")
@login_required
@role_required("manager", "owner")
def api_kpis():
    try:
        sales_total = float(db.session.query(db.func.coalesce(db.func.sum(Sale.total_amount), 0)).scalar() or 0)
        expense_total = float(db.session.query(db.func.coalesce(db.func.sum(Expense.amount), 0)).scalar() or 0)
        inventory_count = InventoryItem.query.count()
        low_stock = InventoryItem.query.filter(InventoryItem.quantity <= InventoryItem.reorder_level).count()
    except Exception:
        app.logger.exception("Failed to compute KPIs")
        sales_total = expense_total = inventory_count = low_stock = 0
    return jsonify({
        "sales_total": sales_total,
        "expense_total": expense_total,
        "profit": sales_total - expense_total,
        "inventory_count": inventory_count,
        "low_stock": low_stock
    })


# -------------------------
# Helper functions for analytics
# -------------------------
def predict_next_30_days(series):
    """
    Simple forecast: average of last 7 days (or available days) scaled to 30 days.
    This is intentionally simple; replace with a proper model later if needed.
    """
    if not series:
        return 0.0
    window = series[-7:] if len(series) >= 7 else series
    try:
        return round(sum(window) / len(window) * 30, 2)
    except Exception:
        return 0.0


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
        ).scalar() or 0
        result.append({"date": day.isoformat(), "sales": float(total)})
    return result


# -------------------------
# Seed data
# -------------------------
def seed_admin():
    """
    Seed initial users and sample data if DB empty.
    Passwords are stronger than the original seeds; require admins to change them in production.
    """
    try:
        if User.query.count() == 0:
            users = [
                ("owner", "Owner123!Strong", "owner"),
                ("manager", "Manager123!Strong", "manager"),
                ("cook", "Cook123!Strong", "cook"),
                ("secretary", "Secretary123!Strong", "secretary"),
            ]
            for username, password, role in users:
                db.session.add(User(
                    username=username,
                    password_hash=generate_password_hash(password),
                    role=role,
                    active=True
                ))
            safe_commit()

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
            safe_commit()
    except Exception:
        app.logger.exception("Seeding failed")


# -------------------------
# Run
# -------------------------
def init_db():
    with app.app_context():
        db.create_all()
        seed_admin()


init_db()

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.getenv("PORT", "8080")),
            debug=os.getenv("FLASK_DEBUG") == "1")
