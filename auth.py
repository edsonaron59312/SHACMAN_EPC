from flask import Blueprint, render_template, request, redirect, url_for, flash
from flask_login import LoginManager, UserMixin, login_user, logout_user, login_required, current_user

# --- CONFIGURACIÓN DE USUARIO MAESTRO (Nivel Enterprise) ---
# En el futuro, estos datos vendrán de una base de datos (PostgreSQL)
MASTER_USER = {
    "id": 1,
    "username": "admin",
    "password": "shacman2026"  # Cambia esta contraseña por la que quieras
}

auth_bp = Blueprint('auth', __name__)
login_manager = LoginManager()
login_manager.login_view = 'auth.login'
login_manager.login_message = "Por favor, inicia sesión para acceder al Dashboard."

class User(UserMixin):
    def __init__(self, id, username):
        self.id = id
        self.username = username

@login_manager.user_loader
def load_user(user_id):
    if int(user_id) == MASTER_USER["id"]:
        return User(MASTER_USER["id"], MASTER_USER["username"])
    return None

@auth_bp.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        username = request.form.get('username')
        password = request.form.get('password')
        if username == MASTER_USER["username"] and password == MASTER_USER["password"]:
            user = User(MASTER_USER["id"], MASTER_USER["username"])
            login_user(user)
            return redirect(url_for('dashboard.dashboard_page'))
        else:
            return render_template('login.html', error="Usuario o contraseña incorrectos.")
    return render_template('login.html')

@auth_bp.route('/logout')
@login_required
def logout():
    logout_user()
    return redirect(url_for('auth.login'))