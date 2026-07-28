from flask import (Flask, render_template, request, redirect,
                     url_for, flash, abort, session, g, send_file)
from werkzeug.middleware.proxy_fix import ProxyFix
import attachments as attachment_store
from attachments import AttachmentError
from auth import (AuthConfigError, AuthExchangeError, SupabaseAuthService,
                  generate_code_verifier)
from models import (claim_unowned_rows, ensure_user, get_db, init_db,
                    log_audit, log_changes, record_login, recompute_next_due)
from datetime import datetime
from urllib.parse import urlsplit
import os

INSTANCE_PATH = os.environ.get('FLASK_INSTANCE_PATH')
app = Flask(__name__, instance_path=INSTANCE_PATH) if INSTANCE_PATH else Flask(__name__)
DEFAULT_SECRET_KEY = 'dev-secret-change-in-production'
app.config['SECRET_KEY'] = os.environ.get('SECRET_KEY', DEFAULT_SECRET_KEY)
if app.config['SECRET_KEY'] == DEFAULT_SECRET_KEY:
    app.logger.warning(
        'SECRET_KEY is the built-in default. The signed session cookie is the '
        'only boundary between tenants, so set SECRET_KEY before serving users.'
    )
# Rows that predate multi-user support have no owner. The first login by this
# address claims them. Set it empty to leave that data permanently unowned.
app.config['LEGACY_OWNER_EMAIL'] = os.environ.get(
    'LEGACY_OWNER_EMAIL',
    'dillera@gmail.com'
).strip().lower()
# The session cookie carries the tenant identity, so mark it Secure wherever
# TLS is available. Left off by default so plain-http local runs still work.
app.config['SESSION_COOKIE_SECURE'] = os.environ.get(
    'SESSION_COOKIE_SECURE', '0'
) == '1'
app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'
# Rejected by Werkzeug before the request body is read, so an oversized upload
# never reaches disk.
app.config['MAX_CONTENT_LENGTH'] = attachment_store.MAX_BYTES

init_db(app)
auth_service = SupabaseAuthService()


class PrefixMiddleware:
    def __init__(self, app, prefix):
        self.app = app
        self.prefix = prefix.rstrip('/')

    def __call__(self, environ, start_response):
        path_info = environ.get('PATH_INFO', '')
        if path_info == self.prefix:
            environ['SCRIPT_NAME'] = self.prefix
            environ['PATH_INFO'] = '/'
            return self.app(environ, start_response)
        if path_info.startswith(f'{self.prefix}/'):
            environ['SCRIPT_NAME'] = self.prefix
            environ['PATH_INFO'] = path_info[len(self.prefix):]
            return self.app(environ, start_response)

        start_response('404 Not Found', [('Content-Type', 'text/plain')])
        return [b'Not Found']


APPLICATION_ROOT = os.environ.get('APPLICATION_ROOT', '').strip()
if APPLICATION_ROOT and APPLICATION_ROOT != '/':
    app.config['APPLICATION_ROOT'] = APPLICATION_ROOT.rstrip('/')
    app.wsgi_app = PrefixMiddleware(app.wsgi_app, app.config['APPLICATION_ROOT'])

# Outermost, so the forwarded scheme and client IP are corrected before the
# prefix is stripped. Without this the app sees plain http behind nginx and
# hands Supabase an http:// callback URL that will not match the allowlist.
# Gunicorn binds to localhost, so only nginx can set these headers.
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

# --- Constants ---

CATEGORIES = [
    ('hvac', 'HVAC', 'bi-thermometer-half'),
    ('electrical', 'Electrical', 'bi-lightning'),
    ('plumbing', 'Plumbing', 'bi-droplet'),
    ('roofing', 'Roofing', 'bi-house'),
    ('appliance', 'Appliance', 'bi-gear'),
    ('painting', 'Painting', 'bi-paint-bucket'),
    ('flooring', 'Flooring', 'bi-grid-3x3'),
    ('landscaping', 'Landscaping', 'bi-tree'),
    ('structural', 'Structural', 'bi-bricks'),
    ('general', 'General', 'bi-tools'),
    ('other', 'Other', 'bi-three-dots'),
]

STATUSES = ['planned', 'in_progress', 'completed', 'cancelled']

PRIORITIES = ['low', 'medium', 'high', 'urgent']

STATUS_COLORS = {
    'planned': 'secondary',
    'in_progress': 'primary',
    'completed': 'success',
    'cancelled': 'danger',
}

PRIORITY_COLORS = {
    'low': '#6c757d',
    'medium': '#0d6efd',
    'high': '#fd7e14',
    'urgent': '#dc3545',
}

CATEGORY_MAP = {c[0]: (c[1], c[2]) for c in CATEGORIES}

# Cadences offered for maintenance. None means as-needed: tracked, never due.
INTERVALS = [
    (1, 'Monthly'),
    (3, 'Quarterly'),
    (6, 'Every 6 months'),
    (12, 'Annually'),
    (24, 'Every 2 years'),
]
INTERVAL_MONTHS = {months for months, _ in INTERVALS}
INTERVAL_LABELS = dict(INTERVALS)

ATTACHMENT_KINDS = attachment_store.KINDS
# Record types that can hold files. Anything else is rejected outright rather
# than trusted from the URL. A work entry has no page of its own, so files
# attached to one send the browser back to the project that owns it.
ATTACHABLE = ('project', 'maintenance', 'project_work')


@app.context_processor
def inject_constants():
    return dict(
        categories=CATEGORIES,
        statuses=STATUSES,
        priorities=PRIORITIES,
        status_colors=STATUS_COLORS,
        priority_colors=PRIORITY_COLORS,
        category_map=CATEGORY_MAP,
        intervals=INTERVALS,
        interval_labels=INTERVAL_LABELS,
        attachment_kinds=ATTACHMENT_KINDS,
        human_size=attachment_store.human_size,
        due_state=due_state,
        current_user=session.get('user'),
    )


def due_state(next_due):
    """How a maintenance item's due date should read: overdue, soon, or fine."""
    if not next_due:
        return ''
    try:
        due = datetime.fromisoformat(str(next_due)[:10]).date()
    except (ValueError, TypeError):
        return ''
    days = (due - datetime.now().date()).days
    if days < 0:
        return 'overdue'
    if days <= 30:
        return 'soon'
    return 'ok'


# --- Tenancy helpers ---

def current_user_id():
    """The owner scope for every query in this request."""
    user_id = g.get('user_id')
    if not user_id:
        abort(401)
    return user_id


def owned_property(id):
    return get_db().execute(
        'SELECT * FROM property WHERE id = ? AND user_id = ?',
        (id, current_user_id())
    ).fetchone()


def owned_vendor(id):
    return get_db().execute(
        'SELECT * FROM vendor WHERE id = ? AND user_id = ?',
        (id, current_user_id())
    ).fetchone()


def owned_project(id):
    return get_db().execute(
        'SELECT * FROM project WHERE id = ? AND user_id = ?',
        (id, current_user_id())
    ).fetchone()


def owned_maintenance(id):
    return get_db().execute(
        'SELECT * FROM maintenance WHERE id = ? AND user_id = ?',
        (id, current_user_id())
    ).fetchone()


def owned_work(id):
    return get_db().execute(
        'SELECT * FROM project_work WHERE id = ? AND user_id = ?',
        (id, current_user_id())
    ).fetchone()


def owned_entity(entity_type, entity_id):
    """The record a file is being attached to, or None if it is not yours."""
    if entity_type == 'project':
        return owned_project(entity_id)
    if entity_type == 'maintenance':
        return owned_maintenance(entity_id)
    if entity_type == 'project_work':
        return owned_work(entity_id)
    return None


def attachment_return_url(entity_type, entity_id):
    """Where to send the browser after attaching or removing a file."""
    if entity_type == 'project':
        return url_for('project_detail', id=entity_id)
    if entity_type == 'maintenance':
        return url_for('maintenance_detail', id=entity_id)
    if entity_type == 'project_work':
        # Work entries live inside their project's page.
        work = owned_work(entity_id)
        if work:
            return url_for('project_detail', id=work['project_id']) + '#work'
    return url_for('dashboard')


def attachments_for(entity_type, entity_id):
    return get_db().execute(
        '''SELECT * FROM attachment
           WHERE user_id = ? AND entity_type = ? AND entity_id = ?
           ORDER BY uploaded_at DESC''',
        (current_user_id(), entity_type, entity_id)
    ).fetchall()


def purge_attachments(user_id, entity_type, entity_ids):
    """Delete rows and files for records that are going away.

    Attachments are keyed by type and id rather than by foreign key, so the
    database will not cascade them; deleting a record has to say so.
    """
    if not entity_ids:
        return
    db = get_db()
    placeholders = ','.join('?' for _ in entity_ids)
    rows = db.execute(
        f'''SELECT id, stored_name FROM attachment
            WHERE user_id = ? AND entity_type = ? AND entity_id IN ({placeholders})''',
        (user_id, entity_type, *entity_ids)
    ).fetchall()
    for row in rows:
        attachment_store.remove(app.instance_path, user_id, row['stored_name'])
    db.execute(
        f'''DELETE FROM attachment
            WHERE user_id = ? AND entity_type = ? AND entity_id IN ({placeholders})''',
        (user_id, entity_type, *entity_ids)
    )
    db.commit()


def parse_int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def app_relative_next(candidate):
    """Reduce a ?next= value to a path inside this app, or None if unusable.

    Absolute and protocol-relative URLs are rejected so a crafted login link
    cannot bounce a freshly authenticated user to another site. Any mount
    prefix is stripped here and re-applied by next_redirect_target(), which
    keeps the value stable no matter where the app is mounted.
    """
    if not candidate or not candidate.startswith('/'):
        return None
    if candidate.startswith('//') or candidate.startswith('/\\'):
        return None
    parsed = urlsplit(candidate)
    if parsed.scheme or parsed.netloc:
        return None
    path = parsed.path + (f'?{parsed.query}' if parsed.query else '')
    root = request.script_root
    if root and (path == root or path.startswith(f'{root}/')):
        path = path[len(root):]
    return path or '/'


def next_redirect_target(candidate):
    """Turn a ?next= value into a URL the browser can follow behind a proxy."""
    return request.script_root + (app_relative_next(candidate) or '/')


def local_referrer():
    """The referring page, but only when it is a page of this app.

    Referer already carries the mount prefix, so it is used as-is.
    """
    referrer = request.referrer
    if not referrer:
        return None
    parsed = urlsplit(referrer)
    if parsed.netloc and parsed.netloc != request.host:
        return None
    return (parsed.path + (f'?{parsed.query}' if parsed.query else '')) or None


@app.before_request
def require_login():
    allowed_endpoints = {'login', 'auth_callback', 'logout', 'static'}
    if request.endpoint in allowed_endpoints:
        return None
    user = session.get('user')
    if user and user.get('id'):
        g.user_id = user['id']
        # Keeps the app_user row alive for foreign keys even if a session
        # outlives the database it was created against.
        ensure_user(user)
        return None
    return redirect(url_for('login', next=request.full_path.rstrip('?')))


def login_failed(message, status=401):
    """Show the sign-in page instead of redirecting back to /login.

    Redirecting would start another provider round trip, and when the provider
    keeps returning the same failure the browser loops between the two forever
    rather than showing anyone the error.
    """
    session.pop('user', None)
    session.pop('pkce_verifier', None)
    flash(message, 'danger')
    return render_template('login.html'), status


@app.route('/login')
def login():
    next_url = app_relative_next(request.args.get('next')) or '/'
    # Held until the callback, where it proves this browser started the flow.
    verifier = generate_code_verifier()
    session['pkce_verifier'] = verifier
    callback_url = url_for('auth_callback', next=next_url, _external=True)
    try:
        return redirect(auth_service.build_google_login_url(callback_url, verifier))
    except AuthConfigError as exc:
        return login_failed(str(exc), status=500)


@app.route('/auth/callback')
def auth_callback():
    next_url = next_redirect_target(request.args.get('next'))
    verifier = session.pop('pkce_verifier', None)

    provider_error = request.args.get('error_description') or request.args.get('error')
    if provider_error:
        return login_failed(f'Google sign-in failed: {provider_error}')

    code = request.args.get('code')
    if not code:
        return login_failed(
            'Supabase did not return an authorization code. Check that the '
            'callback URL is allowlisted in Supabase Auth.'
        )
    if not verifier:
        return login_failed('That sign-in attempt expired. Please try again.')

    try:
        user = auth_service.exchange_code_for_user(code, verifier)
    except (AuthConfigError, AuthExchangeError) as exc:
        return login_failed(str(exc))

    session['user'] = user
    record_login(user)
    claim_legacy_data(user)
    flash('Signed in successfully.', 'success')
    return redirect(next_url)


def claim_legacy_data(user):
    legacy_owner = app.config.get('LEGACY_OWNER_EMAIL')
    if not legacy_owner:
        return
    if (user.get('email') or '').strip().lower() != legacy_owner:
        return
    claimed = claim_unowned_rows(user['id'])
    if claimed:
        flash(f'Imported {claimed} record(s) from before multi-user support.',
              'info')


@app.route('/logout', methods=['POST'])
def logout():
    session.pop('user', None)
    flash('Signed out successfully.', 'success')
    return redirect(url_for('login'))


@app.template_filter('currency')
def currency_filter(value):
    if value is None:
        return '--'
    return f'${value:,.2f}'


@app.template_filter('pretty_date')
def pretty_date_filter(value):
    if not value:
        return '--'
    try:
        dt = datetime.fromisoformat(value)
        return dt.strftime('%b %d, %Y')
    except (ValueError, TypeError):
        return value


@app.template_filter('pretty_datetime')
def pretty_datetime_filter(value):
    if not value:
        return '--'
    try:
        dt = datetime.fromisoformat(value)
        return dt.strftime('%b %d, %Y %I:%M %p')
    except (ValueError, TypeError):
        return value


@app.template_filter('status_label')
def status_label_filter(value):
    return value.replace('_', ' ').title() if value else ''


# --- Dashboard ---

@app.route('/')
def dashboard():
    db = get_db()
    user_id = current_user_id()
    stats = {
        'properties': db.execute(
            'SELECT COUNT(*) FROM property WHERE user_id = ?', (user_id,)
        ).fetchone()[0],
        'active': db.execute(
            "SELECT COUNT(*) FROM project WHERE user_id = ? AND status = 'in_progress'",
            (user_id,)
        ).fetchone()[0],
        'completed': db.execute(
            "SELECT COUNT(*) FROM project WHERE user_id = ? AND status = 'completed'",
            (user_id,)
        ).fetchone()[0],
        'total_spend': db.execute(
            '''SELECT COALESCE(SUM(w.amount), 0) FROM project_work w
               JOIN project p ON w.project_id = p.id
               WHERE w.user_id = ? AND p.status != 'cancelled' ''',
            (user_id,)
        ).fetchone()[0],
    }
    recent_projects = db.execute('''
        SELECT p.*, pr.name as property_name, v.name as vendor_name,
            (SELECT COALESCE(SUM(w.amount), 0) FROM project_work w
             WHERE w.project_id = p.id AND w.user_id = p.user_id) as actual_cost
        FROM project p
        JOIN property pr ON p.property_id = pr.id
        LEFT JOIN vendor v ON p.vendor_id = v.id
        WHERE p.user_id = ?
        ORDER BY p.updated_at DESC LIMIT 5
    ''', (user_id,)).fetchall()
    active_projects = db.execute('''
        SELECT p.*, pr.name as property_name, v.name as vendor_name,
            (SELECT COALESCE(SUM(w.amount), 0) FROM project_work w
             WHERE w.project_id = p.id AND w.user_id = p.user_id) as actual_cost
        FROM project p
        JOIN property pr ON p.property_id = pr.id
        LEFT JOIN vendor v ON p.vendor_id = v.id
        WHERE p.user_id = ? AND p.status = 'in_progress'
        ORDER BY
            CASE p.priority
                WHEN 'urgent' THEN 0
                WHEN 'high' THEN 1
                WHEN 'medium' THEN 2
                WHEN 'low' THEN 3
            END,
            p.date_start DESC
    ''', (user_id,)).fetchall()
    recent_audit = db.execute('''
        SELECT * FROM audit_log WHERE user_id = ?
        ORDER BY timestamp DESC LIMIT 10
    ''', (user_id,)).fetchall()
    # Anything overdue or falling due within the month, soonest first.
    due_maintenance = db.execute('''
        SELECT m.*, pr.name as property_name, v.name as vendor_name
        FROM maintenance m
        JOIN property pr ON m.property_id = pr.id
        LEFT JOIN vendor v ON m.vendor_id = v.id
        WHERE m.user_id = ? AND m.active = 1 AND m.next_due IS NOT NULL
          AND m.next_due <= date('now', '+30 days')
        ORDER BY m.next_due
    ''', (user_id,)).fetchall()
    stats['due'] = len(due_maintenance)
    return render_template('index.html', stats=stats,
                           recent_projects=recent_projects,
                           active_projects=active_projects,
                           due_maintenance=due_maintenance,
                           recent_audit=recent_audit)


# --- Properties ---

@app.route('/properties')
def property_list():
    db = get_db()
    properties = db.execute('''
        SELECT pr.*,
            COUNT(pj.id) as project_count,
            SUM(CASE WHEN pj.status = 'in_progress' THEN 1 ELSE 0 END) as active_count,
            COALESCE((SELECT SUM(w.amount) FROM project_work w
                      WHERE w.user_id = pr.user_id AND w.project_id IN (
                          SELECT id FROM project WHERE property_id = pr.id
                                                   AND user_id = pr.user_id)), 0)
                as total_spend
        FROM property pr
        LEFT JOIN project pj ON pj.property_id = pr.id AND pj.user_id = pr.user_id
        WHERE pr.user_id = ?
        GROUP BY pr.id
        ORDER BY pr.name
    ''', (current_user_id(),)).fetchall()
    return render_template('properties/list.html', properties=properties)


@app.route('/properties/new', methods=['GET', 'POST'])
def property_create():
    if request.method == 'POST':
        user_id = current_user_id()
        name = request.form.get('name', '').strip()
        address = request.form.get('address', '').strip()
        if not name or not address:
            flash('Name and address are required.', 'danger')
            return render_template('properties/form.html', prop=request.form)
        db = get_db()
        cursor = db.execute(
            '''INSERT INTO property (user_id, name, address, city, state, zip_code, notes)
               VALUES (?, ?, ?, ?, ?, ?, ?)''',
            (user_id, name, address,
             request.form.get('city', '').strip(),
             request.form.get('state', '').strip(),
             request.form.get('zip_code', '').strip(),
             request.form.get('notes', '').strip())
        )
        db.commit()
        log_audit(user_id, 'property', cursor.lastrowid, 'created',
                  summary=f'Property "{name}" created')
        flash(f'Property "{name}" created.', 'success')
        return redirect(url_for('property_detail', id=cursor.lastrowid))
    return render_template('properties/form.html', prop=None)


@app.route('/properties/<int:id>')
def property_detail(id):
    db = get_db()
    user_id = current_user_id()
    prop = owned_property(id)
    if not prop:
        abort(404)
    projects = db.execute('''
        SELECT p.*, v.name as vendor_name,
            (SELECT COALESCE(SUM(w.amount), 0) FROM project_work w
             WHERE w.project_id = p.id AND w.user_id = p.user_id) as actual_cost
        FROM project p
        LEFT JOIN vendor v ON p.vendor_id = v.id
        WHERE p.property_id = ? AND p.user_id = ?
        ORDER BY
            CASE p.status
                WHEN 'in_progress' THEN 0
                WHEN 'planned' THEN 1
                WHEN 'completed' THEN 2
                WHEN 'cancelled' THEN 3
            END,
            p.date_start DESC
    ''', (id, user_id)).fetchall()
    audit = db.execute('''
        SELECT a.* FROM audit_log a
        WHERE a.user_id = ?
        AND ((a.entity_type = 'project' AND a.entity_id IN
               (SELECT id FROM project WHERE property_id = ? AND user_id = ?))
        OR (a.entity_type = 'property' AND a.entity_id = ?))
        ORDER BY a.timestamp DESC LIMIT 50
    ''', (user_id, id, user_id, id)).fetchall()
    maintenance = db.execute('''
        SELECT m.*, v.name as vendor_name,
            (SELECT MAX(date_performed) FROM maintenance_visit mv
             WHERE mv.maintenance_id = m.id AND mv.user_id = m.user_id) as last_visit
        FROM maintenance m
        LEFT JOIN vendor v ON m.vendor_id = v.id
        WHERE m.property_id = ? AND m.user_id = ?
        ORDER BY m.active DESC,
            CASE WHEN m.next_due IS NULL THEN 1 ELSE 0 END, m.next_due, m.title
    ''', (id, user_id)).fetchall()
    total_spend = sum(p['actual_cost'] or 0 for p in projects)
    return render_template('properties/detail.html', prop=prop,
                           projects=projects, audit=audit,
                           maintenance=maintenance,
                           total_spend=total_spend)


@app.route('/properties/<int:id>/edit', methods=['GET', 'POST'])
def property_edit(id):
    db = get_db()
    user_id = current_user_id()
    prop = owned_property(id)
    if not prop:
        abort(404)
    if request.method == 'POST':
        name = request.form.get('name', '').strip()
        address = request.form.get('address', '').strip()
        if not name or not address:
            flash('Name and address are required.', 'danger')
            return render_template('properties/form.html', prop=request.form)
        new_data = {
            'name': name,
            'address': address,
            'city': request.form.get('city', '').strip(),
            'state': request.form.get('state', '').strip(),
            'zip_code': request.form.get('zip_code', '').strip(),
            'notes': request.form.get('notes', '').strip(),
        }
        log_changes(user_id, 'property', id, prop, new_data,
                     ['name', 'address', 'city', 'state', 'zip_code', 'notes'])
        db.execute(
            '''UPDATE property SET name=?, address=?, city=?, state=?,
               zip_code=?, notes=?, updated_at=CURRENT_TIMESTAMP
               WHERE id=? AND user_id=?''',
            (new_data['name'], new_data['address'], new_data['city'],
             new_data['state'], new_data['zip_code'], new_data['notes'],
             id, user_id)
        )
        db.commit()
        flash(f'Property "{name}" updated.', 'success')
        return redirect(url_for('property_detail', id=id))
    return render_template('properties/form.html', prop=prop)


@app.route('/properties/<int:id>/delete', methods=['POST'])
def property_delete(id):
    db = get_db()
    user_id = current_user_id()
    prop = owned_property(id)
    if not prop:
        abort(404)
    # Projects and maintenance items cascade with the property, but their files
    # are keyed by type and id rather than by foreign key, so collect them
    # before the rows that name them disappear.
    child_projects = [r['id'] for r in db.execute(
        'SELECT id FROM project WHERE property_id = ? AND user_id = ?', (id, user_id))]
    child_maintenance = [r['id'] for r in db.execute(
        'SELECT id FROM maintenance WHERE property_id = ? AND user_id = ?', (id, user_id))]
    child_work = [r['id'] for r in db.execute(
        '''SELECT w.id FROM project_work w JOIN project p ON w.project_id = p.id
           WHERE p.property_id = ? AND w.user_id = ?''', (id, user_id))]
    purge_attachments(user_id, 'project_work', child_work)
    purge_attachments(user_id, 'project', child_projects)
    purge_attachments(user_id, 'maintenance', child_maintenance)
    db.execute('DELETE FROM property WHERE id = ? AND user_id = ?', (id, user_id))
    db.commit()
    log_audit(user_id, 'property', id, 'deleted',
              summary=f'Property "{prop["name"]}" deleted')
    flash(f'Property "{prop["name"]}" deleted.', 'warning')
    return redirect(url_for('property_list'))


# --- Vendors ---

@app.route('/vendors')
def vendor_list():
    db = get_db()
    vendors = db.execute('''
        SELECT v.*,
            COUNT(p.id) as project_count
        FROM vendor v
        LEFT JOIN project p ON p.vendor_id = v.id AND p.user_id = v.user_id
        WHERE v.user_id = ?
        GROUP BY v.id
        ORDER BY v.name
    ''', (current_user_id(),)).fetchall()
    return render_template('vendors/list.html', vendors=vendors)


@app.route('/vendors/new', methods=['GET', 'POST'])
def vendor_create():
    if request.method == 'POST':
        user_id = current_user_id()
        name = request.form.get('name', '').strip()
        if not name:
            flash('Vendor name is required.', 'danger')
            return render_template('vendors/form.html', vendor=request.form)
        db = get_db()
        cursor = db.execute(
            '''INSERT INTO vendor (user_id, name, phone, email, specialty, website, notes)
               VALUES (?, ?, ?, ?, ?, ?, ?)''',
            (user_id, name,
             request.form.get('phone', '').strip(),
             request.form.get('email', '').strip(),
             request.form.get('specialty', '').strip(),
             request.form.get('website', '').strip(),
             request.form.get('notes', '').strip())
        )
        db.commit()
        log_audit(user_id, 'vendor', cursor.lastrowid, 'created',
                  summary=f'Vendor "{name}" created')
        flash(f'Vendor "{name}" created.', 'success')
        return redirect(url_for('vendor_list'))
    return render_template('vendors/form.html', vendor=None)


@app.route('/vendors/<int:id>/edit', methods=['GET', 'POST'])
def vendor_edit(id):
    db = get_db()
    user_id = current_user_id()
    vendor = owned_vendor(id)
    if not vendor:
        abort(404)
    if request.method == 'POST':
        name = request.form.get('name', '').strip()
        if not name:
            flash('Vendor name is required.', 'danger')
            return render_template('vendors/form.html', vendor=request.form)
        new_data = {
            'name': name,
            'phone': request.form.get('phone', '').strip(),
            'email': request.form.get('email', '').strip(),
            'specialty': request.form.get('specialty', '').strip(),
            'website': request.form.get('website', '').strip(),
            'notes': request.form.get('notes', '').strip(),
        }
        log_changes(user_id, 'vendor', id, vendor, new_data,
                     ['name', 'phone', 'email', 'specialty', 'website', 'notes'])
        db.execute(
            '''UPDATE vendor SET name=?, phone=?, email=?, specialty=?,
               website=?, notes=?, updated_at=CURRENT_TIMESTAMP
               WHERE id=? AND user_id=?''',
            (new_data['name'], new_data['phone'], new_data['email'],
             new_data['specialty'], new_data['website'], new_data['notes'],
             id, user_id)
        )
        db.commit()
        flash(f'Vendor "{name}" updated.', 'success')
        return redirect(url_for('vendor_list'))
    return render_template('vendors/form.html', vendor=vendor)


@app.route('/vendors/<int:id>/delete', methods=['POST'])
def vendor_delete(id):
    db = get_db()
    user_id = current_user_id()
    vendor = owned_vendor(id)
    if not vendor:
        abort(404)
    db.execute(
        'UPDATE project SET vendor_id = NULL WHERE vendor_id = ? AND user_id = ?',
        (id, user_id)
    )
    db.execute('DELETE FROM vendor WHERE id = ? AND user_id = ?', (id, user_id))
    db.commit()
    log_audit(user_id, 'vendor', id, 'deleted',
              summary=f'Vendor "{vendor["name"]}" deleted')
    flash(f'Vendor "{vendor["name"]}" deleted.', 'warning')
    return redirect(url_for('vendor_list'))


# --- Projects ---

@app.route('/projects')
def project_list():
    db = get_db()
    user_id = current_user_id()
    status_filter = request.args.get('status', '')
    category_filter = request.args.get('category', '')
    property_filter = request.args.get('property_id', '')

    query = '''
        SELECT p.*, pr.name as property_name, v.name as vendor_name,
            (SELECT COALESCE(SUM(w.amount), 0) FROM project_work w
             WHERE w.project_id = p.id AND w.user_id = p.user_id) as actual_cost
        FROM project p
        JOIN property pr ON p.property_id = pr.id
        LEFT JOIN vendor v ON p.vendor_id = v.id
        WHERE p.user_id = ?
    '''
    params = [user_id]
    if status_filter:
        query += ' AND p.status = ?'
        params.append(status_filter)
    if category_filter:
        query += ' AND p.category = ?'
        params.append(category_filter)
    if parse_int(property_filter) is not None:
        query += ' AND p.property_id = ?'
        params.append(parse_int(property_filter))

    query += '''
        ORDER BY
            CASE p.status
                WHEN 'in_progress' THEN 0
                WHEN 'planned' THEN 1
                WHEN 'completed' THEN 2
                WHEN 'cancelled' THEN 3
            END,
            p.updated_at DESC
    '''
    projects = db.execute(query, params).fetchall()
    properties = db.execute(
        'SELECT id, name FROM property WHERE user_id = ? ORDER BY name', (user_id,)
    ).fetchall()
    return render_template('projects/list.html', projects=projects,
                           properties=properties,
                           status_filter=status_filter,
                           category_filter=category_filter,
                           property_filter=property_filter)


def project_form_options(user_id):
    db = get_db()
    return (
        db.execute('SELECT id, name FROM property WHERE user_id = ? ORDER BY name',
                   (user_id,)).fetchall(),
        db.execute('SELECT id, name FROM vendor WHERE user_id = ? ORDER BY name',
                   (user_id,)).fetchall(),
    )


def project_form_input(user_id):
    """Validate submitted project fields, returning (data, error).

    property_id and vendor_id are checked against the current user so a project
    can never be attached to another tenant's records.
    """
    title = request.form.get('title', '').strip()
    property_id = parse_int(request.form.get('property_id'))
    if not title or property_id is None:
        return None, 'Title and property are required.'
    if not owned_property(property_id):
        return None, 'Select a valid property.'

    vendor_id = parse_int(request.form.get('vendor_id'))
    if vendor_id is not None and not owned_vendor(vendor_id):
        return None, 'Select a valid vendor.'

    status = request.form.get('status', 'planned')
    if status not in STATUSES:
        return None, 'Select a valid status.'
    priority = request.form.get('priority', 'medium')
    if priority not in PRIORITIES:
        return None, 'Select a valid priority.'
    category = request.form.get('category', 'general')
    if category not in CATEGORY_MAP:
        return None, 'Select a valid category.'

    return {
        'property_id': property_id,
        'vendor_id': vendor_id,
        'title': title,
        'description': request.form.get('description', '').strip(),
        'category': category,
        'status': status,
        'date_start': request.form.get('date_start', '').strip() or None,
        'date_end': request.form.get('date_end', '').strip() or None,
        'priority': priority,
        'notes': request.form.get('notes', '').strip(),
    }, None


@app.route('/projects/new', methods=['GET', 'POST'])
def project_create():
    db = get_db()
    user_id = current_user_id()
    if request.method == 'POST':
        data, error = project_form_input(user_id)
        if error:
            flash(error, 'danger')
            properties, vendors = project_form_options(user_id)
            return render_template('projects/form.html', project=request.form,
                                   properties=properties, vendors=vendors)

        cursor = db.execute(
            '''INSERT INTO project (user_id, property_id, vendor_id, title, description,
               category, status, date_start, date_end, priority, notes)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)''',
            (user_id, data['property_id'], data['vendor_id'], data['title'],
             data['description'], data['category'], data['status'],
             data['date_start'], data['date_end'], data['priority'], data['notes'])
        )
        db.commit()
        log_audit(user_id, 'project', cursor.lastrowid, 'created',
                  summary=f'Project "{data["title"]}" created')
        flash(f'Project "{data["title"]}" created.', 'success')
        return redirect(url_for('project_detail', id=cursor.lastrowid))

    properties, vendors = project_form_options(user_id)
    pre_property = request.args.get('property_id', '')
    return render_template('projects/form.html', project=None,
                           properties=properties, vendors=vendors,
                           pre_property=pre_property)


@app.route('/projects/<int:id>')
def project_detail(id):
    db = get_db()
    user_id = current_user_id()
    project = db.execute('''
        SELECT p.*, pr.name as property_name, pr.id as prop_id,
               v.name as vendor_name, v.phone as vendor_phone,
               v.email as vendor_email,
               (SELECT COALESCE(SUM(w.amount), 0) FROM project_work w
             WHERE w.project_id = p.id AND w.user_id = p.user_id) as actual_cost
        FROM project p
        JOIN property pr ON p.property_id = pr.id
        LEFT JOIN vendor v ON p.vendor_id = v.id
        WHERE p.id = ? AND p.user_id = ?
    ''', (id, user_id)).fetchone()
    if not project:
        abort(404)
    audit = db.execute('''
        SELECT * FROM audit_log
        WHERE user_id = ? AND entity_type = 'project' AND entity_id = ?
        ORDER BY timestamp DESC
    ''', (user_id, id)).fetchall()
    work = db.execute('''
        SELECT w.*, v.name as vendor_name
        FROM project_work w
        LEFT JOIN vendor v ON w.vendor_id = v.id
        WHERE w.project_id = ? AND w.user_id = ?
        ORDER BY w.date_performed DESC, w.id DESC
    ''', (id, user_id)).fetchall()
    work_files = {entry['id']: attachments_for('project_work', entry['id'])
                  for entry in work}
    vendors = db.execute(
        'SELECT id, name FROM vendor WHERE user_id = ? ORDER BY name', (user_id,)
    ).fetchall()

    return render_template('projects/detail.html', project=project, audit=audit,
                           work=work, work_files=work_files, vendors=vendors,
                           files=attachments_for('project', id))


@app.route('/projects/<int:id>/edit', methods=['GET', 'POST'])
def project_edit(id):
    db = get_db()
    user_id = current_user_id()
    project = owned_project(id)
    if not project:
        abort(404)
    if request.method == 'POST':
        new_data, error = project_form_input(user_id)
        if error:
            flash(error, 'danger')
            properties, vendors = project_form_options(user_id)
            return render_template('projects/form.html', project=request.form,
                                   properties=properties, vendors=vendors)

        log_changes(user_id, 'project', id, project, new_data,
                     ['title', 'description', 'category', 'status',
                      'date_start', 'date_end', 'priority', 'notes',
                      'vendor_id', 'property_id'])
        db.execute(
            '''UPDATE project SET property_id=?, vendor_id=?, title=?,
               description=?, category=?, status=?, date_start=?,
               date_end=?, priority=?, notes=?, updated_at=CURRENT_TIMESTAMP
               WHERE id=? AND user_id=?''',
            (new_data['property_id'], new_data['vendor_id'], new_data['title'],
             new_data['description'], new_data['category'], new_data['status'],
             new_data['date_start'], new_data['date_end'],
             new_data['priority'], new_data['notes'], id, user_id)
        )
        db.commit()
        flash(f'Project "{new_data["title"]}" updated.', 'success')
        return redirect(url_for('project_detail', id=id))

    properties, vendors = project_form_options(user_id)
    return render_template('projects/form.html', project=project,
                           properties=properties, vendors=vendors)


@app.route('/projects/<int:id>/delete', methods=['POST'])
def project_delete(id):
    db = get_db()
    user_id = current_user_id()
    project = owned_project(id)
    if not project:
        abort(404)
    property_id = project['property_id']
    work_ids = [r['id'] for r in db.execute(
        'SELECT id FROM project_work WHERE project_id = ? AND user_id = ?',
        (id, user_id))]
    purge_attachments(user_id, 'project_work', work_ids)
    purge_attachments(user_id, 'project', [id])
    db.execute('DELETE FROM project WHERE id = ? AND user_id = ?', (id, user_id))
    db.commit()
    log_audit(user_id, 'project', id, 'deleted',
              summary=f'Project "{project["title"]}" deleted')
    flash(f'Project "{project["title"]}" deleted.', 'warning')
    return redirect(url_for('property_detail', id=property_id))


def work_form_input(project):
    """Validate a work entry's fields, returning (data, error).

    Used by both add and edit so the two cannot drift apart.
    """
    date_performed = request.form.get('date_performed', '').strip()
    if not date_performed:
        return None, 'A date is required to log work.'

    vendor_id = parse_int(request.form.get('vendor_id'))
    if vendor_id is not None and not owned_vendor(vendor_id):
        return None, 'Select a valid vendor.'
    # Blank falls back to the project's main contractor.
    if vendor_id is None:
        vendor_id = project['vendor_id']

    amount_str = request.form.get('amount', '').strip()
    try:
        amount = float(amount_str) if amount_str else None
    except ValueError:
        return None, 'Amount must be a number.'

    return {
        'vendor_id': vendor_id,
        'date_performed': date_performed,
        'amount': amount,
        'description': request.form.get('description', '').strip(),
        'notes': request.form.get('notes', '').strip(),
    }, None


@app.route('/projects/<int:id>/work', methods=['POST'])
def project_work_create(id):
    db = get_db()
    user_id = current_user_id()
    project = owned_project(id)
    if not project:
        abort(404)

    back = redirect(url_for('project_detail', id=id) + '#work')
    data, error = work_form_input(project)
    if error:
        flash(error, 'danger')
        return back

    db.execute(
        '''INSERT INTO project_work (user_id, project_id, vendor_id,
           date_performed, amount, description, notes)
           VALUES (?, ?, ?, ?, ?, ?, ?)''',
        (user_id, id, data['vendor_id'], data['date_performed'], data['amount'],
         data['description'], data['notes'])
    )
    db.commit()
    log_audit(user_id, 'project', id, 'work_logged',
              field_name='amount', new_value=data['amount'],
              summary=f'Work logged for {data["date_performed"]}'
                      + (f': {data["description"]}' if data['description'] else ''))
    flash('Work entry added.', 'success')
    return back


@app.route('/projects/<int:id>/work/<int:work_id>/edit', methods=['POST'])
def project_work_edit(id, work_id):
    db = get_db()
    user_id = current_user_id()
    project = owned_project(id)
    if not project:
        abort(404)
    entry = db.execute(
        '''SELECT * FROM project_work
           WHERE id = ? AND project_id = ? AND user_id = ?''',
        (work_id, id, user_id)
    ).fetchone()
    if not entry:
        abort(404)

    back = redirect(url_for('project_detail', id=id) + '#work')
    data, error = work_form_input(project)
    if error:
        flash(error, 'danger')
        return back

    # Recorded against the project, so a corrected amount is visible in its
    # history rather than changing the total with no trace.
    log_changes(user_id, 'project', id, entry, data,
                ['date_performed', 'amount', 'description', 'notes', 'vendor_id'])
    db.execute(
        '''UPDATE project_work SET vendor_id=?, date_performed=?, amount=?,
           description=?, notes=? WHERE id=? AND user_id=?''',
        (data['vendor_id'], data['date_performed'], data['amount'],
         data['description'], data['notes'], work_id, user_id)
    )
    db.commit()
    flash('Work entry updated.', 'success')
    return back


@app.route('/projects/<int:id>/work/<int:work_id>/delete', methods=['POST'])
def project_work_delete(id, work_id):
    db = get_db()
    user_id = current_user_id()
    if not owned_project(id):
        abort(404)
    entry = db.execute(
        '''SELECT * FROM project_work
           WHERE id = ? AND project_id = ? AND user_id = ?''',
        (work_id, id, user_id)
    ).fetchone()
    if not entry:
        abort(404)

    # The entry's own files have no foreign key to it, so remove them here.
    purge_attachments(user_id, 'project_work', [work_id])
    db.execute('DELETE FROM project_work WHERE id = ? AND user_id = ?',
               (work_id, user_id))
    db.commit()
    log_audit(user_id, 'project', id, 'work_deleted',
              old_value=entry['amount'],
              summary=f'Work entry of {entry["date_performed"]} deleted')
    flash('Work entry deleted.', 'warning')
    return redirect(url_for('project_detail', id=id) + '#work')


@app.route('/projects/<int:id>/status', methods=['POST'])
def project_status_update(id):
    db = get_db()
    user_id = current_user_id()
    project = owned_project(id)
    if not project:
        abort(404)
    new_status = request.form.get('status')
    if new_status not in STATUSES:
        abort(400)
    old_status = project['status']
    if old_status != new_status:
        log_audit(user_id, 'project', id, 'status_changed',
                  field_name='status', old_value=old_status, new_value=new_status,
                  summary=f'Status changed from "{old_status}" to "{new_status}"')
        db.execute(
            '''UPDATE project SET status=?, updated_at=CURRENT_TIMESTAMP
               WHERE id=? AND user_id=?''',
            (new_status, id, user_id)
        )
        db.commit()
        flash(f'Project status updated to {new_status.replace("_", " ").title()}.', 'success')
    return redirect(local_referrer() or url_for('project_detail', id=id))


# --- Maintenance ---

def maintenance_form_options(user_id):
    db = get_db()
    return (
        db.execute('SELECT id, name FROM property WHERE user_id = ? ORDER BY name',
                   (user_id,)).fetchall(),
        db.execute('SELECT id, name FROM vendor WHERE user_id = ? ORDER BY name',
                   (user_id,)).fetchall(),
    )


def maintenance_form_input(user_id):
    """Validate submitted maintenance fields, returning (data, error)."""
    title = request.form.get('title', '').strip()
    property_id = parse_int(request.form.get('property_id'))
    if not title or property_id is None:
        return None, 'Title and property are required.'
    if not owned_property(property_id):
        return None, 'Select a valid property.'

    vendor_id = parse_int(request.form.get('vendor_id'))
    if vendor_id is not None and not owned_vendor(vendor_id):
        return None, 'Select a valid vendor.'

    interval_months = parse_int(request.form.get('interval_months'))
    if interval_months is not None and interval_months not in INTERVAL_MONTHS:
        return None, 'Select a valid schedule.'

    category = request.form.get('category', 'general')
    if category not in CATEGORY_MAP:
        return None, 'Select a valid category.'

    return {
        'property_id': property_id,
        'vendor_id': vendor_id,
        'title': title,
        'category': category,
        'description': request.form.get('description', '').strip(),
        'interval_months': interval_months,
        'active': 1 if request.form.get('active', '1') == '1' else 0,
        'notes': request.form.get('notes', '').strip(),
    }, None


@app.route('/maintenance')
def maintenance_list():
    db = get_db()
    user_id = current_user_id()
    property_filter = parse_int(request.args.get('property_id'))

    query = '''
        SELECT m.*, pr.name as property_name, v.name as vendor_name,
            (SELECT COUNT(*) FROM maintenance_visit mv
             WHERE mv.maintenance_id = m.id AND mv.user_id = m.user_id) as visit_count,
            (SELECT MAX(date_performed) FROM maintenance_visit mv
             WHERE mv.maintenance_id = m.id AND mv.user_id = m.user_id) as last_visit
        FROM maintenance m
        JOIN property pr ON m.property_id = pr.id
        LEFT JOIN vendor v ON m.vendor_id = v.id
        WHERE m.user_id = ?
    '''
    params = [user_id]
    if property_filter is not None:
        query += ' AND m.property_id = ?'
        params.append(property_filter)
    # Active first, then whatever falls due soonest. Items with no schedule
    # sort last rather than ahead of everything.
    query += '''
        ORDER BY m.active DESC,
            CASE WHEN m.next_due IS NULL THEN 1 ELSE 0 END,
            m.next_due, m.title
    '''
    items = db.execute(query, params).fetchall()
    properties = db.execute(
        'SELECT id, name FROM property WHERE user_id = ? ORDER BY name', (user_id,)
    ).fetchall()
    return render_template('maintenance/list.html', items=items,
                           properties=properties,
                           property_filter=request.args.get('property_id', ''))


@app.route('/maintenance/new', methods=['GET', 'POST'])
def maintenance_create():
    db = get_db()
    user_id = current_user_id()
    if request.method == 'POST':
        data, error = maintenance_form_input(user_id)
        if error:
            flash(error, 'danger')
            properties, vendors = maintenance_form_options(user_id)
            return render_template('maintenance/form.html', item=request.form,
                                   properties=properties, vendors=vendors)

        # A schedule with no visit yet falls due from today, so a new item does
        # not sit with an empty due date until someone logs work.
        next_due = None
        if data['interval_months']:
            start = request.form.get('start_date', '').strip() or datetime.now().date().isoformat()
            next_due = start

        cursor = db.execute(
            '''INSERT INTO maintenance (user_id, property_id, vendor_id, title,
               category, description, interval_months, next_due, active, notes)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)''',
            (user_id, data['property_id'], data['vendor_id'], data['title'],
             data['category'], data['description'], data['interval_months'],
             next_due, data['active'], data['notes'])
        )
        db.commit()
        log_audit(user_id, 'maintenance', cursor.lastrowid, 'created',
                  summary=f'Maintenance "{data["title"]}" created')
        flash(f'Maintenance "{data["title"]}" created.', 'success')
        return redirect(url_for('maintenance_detail', id=cursor.lastrowid))

    properties, vendors = maintenance_form_options(user_id)
    return render_template('maintenance/form.html', item=None,
                           properties=properties, vendors=vendors,
                           pre_property=request.args.get('property_id', ''))


@app.route('/maintenance/<int:id>')
def maintenance_detail(id):
    db = get_db()
    user_id = current_user_id()
    item = db.execute('''
        SELECT m.*, pr.name as property_name, v.name as vendor_name
        FROM maintenance m
        JOIN property pr ON m.property_id = pr.id
        LEFT JOIN vendor v ON m.vendor_id = v.id
        WHERE m.id = ? AND m.user_id = ?
    ''', (id, user_id)).fetchone()
    if not item:
        abort(404)

    visits = db.execute('''
        SELECT mv.*, v.name as vendor_name
        FROM maintenance_visit mv
        LEFT JOIN vendor v ON mv.vendor_id = v.id
        WHERE mv.maintenance_id = ? AND mv.user_id = ?
        ORDER BY mv.date_performed DESC, mv.id DESC
    ''', (id, user_id)).fetchall()
    vendors = db.execute(
        'SELECT id, name FROM vendor WHERE user_id = ? ORDER BY name', (user_id,)
    ).fetchall()
    audit = db.execute('''
        SELECT * FROM audit_log
        WHERE user_id = ? AND entity_type = 'maintenance' AND entity_id = ?
        ORDER BY timestamp DESC LIMIT 50
    ''', (user_id, id)).fetchall()

    total_spend = sum(v['cost'] for v in visits if v['cost'])
    return render_template('maintenance/detail.html', item=item, visits=visits,
                           vendors=vendors, audit=audit,
                           total_spend=total_spend,
                           files=attachments_for('maintenance', id))


@app.route('/maintenance/<int:id>/edit', methods=['GET', 'POST'])
def maintenance_edit(id):
    db = get_db()
    user_id = current_user_id()
    item = owned_maintenance(id)
    if not item:
        abort(404)
    if request.method == 'POST':
        data, error = maintenance_form_input(user_id)
        if error:
            flash(error, 'danger')
            properties, vendors = maintenance_form_options(user_id)
            return render_template('maintenance/form.html', item=request.form,
                                   properties=properties, vendors=vendors)

        log_changes(user_id, 'maintenance', id, item, data,
                    ['title', 'category', 'description', 'interval_months',
                     'active', 'notes', 'vendor_id', 'property_id'])
        db.execute(
            '''UPDATE maintenance SET property_id=?, vendor_id=?, title=?,
               category=?, description=?, interval_months=?, active=?, notes=?,
               updated_at=CURRENT_TIMESTAMP
               WHERE id=? AND user_id=?''',
            (data['property_id'], data['vendor_id'], data['title'],
             data['category'], data['description'], data['interval_months'],
             data['active'], data['notes'], id, user_id)
        )
        db.commit()
        # The cadence may have changed, so the due date has to follow it.
        recompute_next_due(user_id, id)
        flash(f'Maintenance "{data["title"]}" updated.', 'success')
        return redirect(url_for('maintenance_detail', id=id))

    properties, vendors = maintenance_form_options(user_id)
    return render_template('maintenance/form.html', item=item,
                           properties=properties, vendors=vendors)


@app.route('/maintenance/<int:id>/delete', methods=['POST'])
def maintenance_delete(id):
    db = get_db()
    user_id = current_user_id()
    item = owned_maintenance(id)
    if not item:
        abort(404)
    purge_attachments(user_id, 'maintenance', [id])
    db.execute('DELETE FROM maintenance WHERE id = ? AND user_id = ?', (id, user_id))
    db.commit()
    log_audit(user_id, 'maintenance', id, 'deleted',
              summary=f'Maintenance "{item["title"]}" deleted')
    flash(f'Maintenance "{item["title"]}" deleted.', 'warning')
    return redirect(url_for('maintenance_list'))


def visit_form_input(item):
    """Validate a visit's fields, returning (data, error)."""
    date_performed = request.form.get('date_performed', '').strip()
    if not date_performed:
        return None, 'A date is required to log a visit.'

    vendor_id = parse_int(request.form.get('vendor_id'))
    if vendor_id is not None and not owned_vendor(vendor_id):
        return None, 'Select a valid vendor.'
    # Blank falls back to the item's usual vendor.
    if vendor_id is None:
        vendor_id = item['vendor_id']

    cost_str = request.form.get('cost', '').strip()
    try:
        cost = float(cost_str) if cost_str else None
    except ValueError:
        return None, 'Cost must be a number.'

    return {
        'vendor_id': vendor_id,
        'date_performed': date_performed,
        'cost': cost,
        'notes': request.form.get('notes', '').strip(),
    }, None


@app.route('/maintenance/<int:id>/visits/<int:visit_id>/edit', methods=['POST'])
def maintenance_visit_edit(id, visit_id):
    db = get_db()
    user_id = current_user_id()
    item = owned_maintenance(id)
    if not item:
        abort(404)
    visit = db.execute(
        '''SELECT * FROM maintenance_visit
           WHERE id = ? AND maintenance_id = ? AND user_id = ?''',
        (visit_id, id, user_id)
    ).fetchone()
    if not visit:
        abort(404)

    back = redirect(url_for('maintenance_detail', id=id))
    data, error = visit_form_input(item)
    if error:
        flash(error, 'danger')
        return back

    log_changes(user_id, 'maintenance', id, visit, data,
                ['date_performed', 'cost', 'notes', 'vendor_id'])
    db.execute(
        '''UPDATE maintenance_visit SET vendor_id=?, date_performed=?, cost=?,
           notes=? WHERE id=? AND user_id=?''',
        (data['vendor_id'], data['date_performed'], data['cost'],
         data['notes'], visit_id, user_id)
    )
    db.commit()
    # Correcting a visit's date moves the schedule that was derived from it.
    next_due = recompute_next_due(user_id, id)
    if next_due:
        flash(f'Visit updated. Next due {next_due}.', 'success')
    else:
        flash('Visit updated.', 'success')
    return back


@app.route('/maintenance/<int:id>/visits', methods=['POST'])
def maintenance_visit_create(id):
    db = get_db()
    user_id = current_user_id()
    item = owned_maintenance(id)
    if not item:
        abort(404)

    data, error = visit_form_input(item)
    if error:
        flash(error, 'danger')
        return redirect(url_for('maintenance_detail', id=id))
    date_performed = data['date_performed']

    db.execute(
        '''INSERT INTO maintenance_visit
           (user_id, maintenance_id, vendor_id, date_performed, cost, notes)
           VALUES (?, ?, ?, ?, ?, ?)''',
        (user_id, id, data['vendor_id'], date_performed, data['cost'],
         data['notes'])
    )
    db.commit()
    next_due = recompute_next_due(user_id, id)
    log_audit(user_id, 'maintenance', id, 'visit_logged',
              field_name='date_performed', new_value=date_performed,
              summary=f'Visit logged for {date_performed}')

    if next_due:
        flash(f'Visit logged. Next due {next_due}.', 'success')
    else:
        flash('Visit logged.', 'success')
    return redirect(url_for('maintenance_detail', id=id))


@app.route('/maintenance/<int:id>/visits/<int:visit_id>/delete', methods=['POST'])
def maintenance_visit_delete(id, visit_id):
    db = get_db()
    user_id = current_user_id()
    if not owned_maintenance(id):
        abort(404)
    visit = db.execute(
        '''SELECT * FROM maintenance_visit
           WHERE id = ? AND maintenance_id = ? AND user_id = ?''',
        (visit_id, id, user_id)
    ).fetchone()
    if not visit:
        abort(404)

    db.execute('DELETE FROM maintenance_visit WHERE id = ? AND user_id = ?',
               (visit_id, user_id))
    db.commit()
    recompute_next_due(user_id, id)
    log_audit(user_id, 'maintenance', id, 'visit_deleted',
              summary=f'Visit of {visit["date_performed"]} deleted')
    flash('Visit deleted.', 'warning')
    return redirect(url_for('maintenance_detail', id=id))


# --- Attachments ---

@app.route('/attachments/<entity_type>/<int:entity_id>', methods=['POST'])
def attachment_upload(entity_type, entity_id):
    if entity_type not in ATTACHABLE:
        abort(404)
    user_id = current_user_id()
    parent = owned_entity(entity_type, entity_id)
    if not parent:
        abort(404)

    back = redirect(attachment_return_url(entity_type, entity_id))
    upload = request.files.get('file')
    if not upload or not upload.filename:
        flash('Choose a file to upload.', 'danger')
        return back

    kind = request.form.get('kind', 'other')
    if kind not in ATTACHMENT_KINDS:
        kind = 'other'

    try:
        stored = attachment_store.store(upload, app.instance_path, user_id)
    except AttachmentError as exc:
        flash(str(exc), 'danger')
        return back

    db = get_db()
    db.execute(
        '''INSERT INTO attachment (user_id, entity_type, entity_id, kind,
           filename, stored_name, content_type, size_bytes)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)''',
        (user_id, entity_type, entity_id, kind, stored['filename'],
         stored['stored_name'], stored['content_type'], stored['size_bytes'])
    )
    db.commit()
    log_audit(user_id, entity_type, entity_id, 'attachment_added',
              new_value=stored['filename'],
              summary=f'{kind.title()} "{stored["filename"]}" attached')
    flash(f'Attached "{stored["filename"]}".', 'success')
    return back


@app.route('/attachments/<int:id>/download')
def attachment_download(id):
    user_id = current_user_id()
    row = get_db().execute(
        'SELECT * FROM attachment WHERE id = ? AND user_id = ?', (id, user_id)
    ).fetchone()
    if not row:
        abort(404)

    try:
        path = attachment_store.stored_path(app.instance_path, user_id,
                                            row['stored_name'])
    except AttachmentError:
        abort(404)
    if not os.path.exists(path):
        abort(404)

    # Only types known to be safe render in the page's origin; the rest
    # download, so an unexpected file can never execute here.
    inline = row['content_type'] in attachment_store.INLINE_TYPES
    response = send_file(path, mimetype=row['content_type'],
                         as_attachment=not inline,
                         download_name=row['filename'])
    response.headers['X-Content-Type-Options'] = 'nosniff'
    return response


@app.route('/attachments/<int:id>/edit', methods=['POST'])
def attachment_edit(id):
    """Relabel a file. The bytes are immutable: replacing content means
    uploading again, so only the label and display name can change."""
    user_id = current_user_id()
    db = get_db()
    row = db.execute(
        'SELECT * FROM attachment WHERE id = ? AND user_id = ?', (id, user_id)
    ).fetchone()
    if not row:
        abort(404)

    kind = request.form.get('kind', row['kind'])
    if kind not in ATTACHMENT_KINDS:
        kind = row['kind']
    filename = request.form.get('filename', '').strip() or row['filename']
    # The stored name is what is on disk; this is only what is shown and sent
    # as the download name, so keep it a bare name.
    filename = os.path.basename(filename)[:255]

    db.execute(
        'UPDATE attachment SET kind = ?, filename = ? WHERE id = ? AND user_id = ?',
        (kind, filename, id, user_id)
    )
    db.commit()
    if kind != row['kind'] or filename != row['filename']:
        log_audit(user_id, row['entity_type'], row['entity_id'],
                  'attachment_updated', old_value=f'{row["kind"]}/{row["filename"]}',
                  new_value=f'{kind}/{filename}',
                  summary=f'Attachment relabelled to "{filename}" ({kind})')
        flash('Attachment updated.', 'success')
    return redirect(attachment_return_url(row['entity_type'], row['entity_id']))


@app.route('/attachments/<int:id>/delete', methods=['POST'])
def attachment_delete(id):
    user_id = current_user_id()
    db = get_db()
    row = db.execute(
        'SELECT * FROM attachment WHERE id = ? AND user_id = ?', (id, user_id)
    ).fetchone()
    if not row:
        abort(404)

    attachment_store.remove(app.instance_path, user_id, row['stored_name'])
    db.execute('DELETE FROM attachment WHERE id = ? AND user_id = ?', (id, user_id))
    db.commit()
    log_audit(user_id, row['entity_type'], row['entity_id'], 'attachment_removed',
              old_value=row['filename'],
              summary=f'Attachment "{row["filename"]}" removed')
    flash(f'Removed "{row["filename"]}".', 'warning')

    return redirect(attachment_return_url(row['entity_type'], row['entity_id']))


# --- Audit Log ---

@app.route('/audit')
def audit_log_view():
    db = get_db()
    entity_type = request.args.get('entity_type', '')
    query = 'SELECT * FROM audit_log WHERE user_id = ?'
    params = [current_user_id()]
    if entity_type:
        query += ' AND entity_type = ?'
        params.append(entity_type)
    query += ' ORDER BY timestamp DESC LIMIT 200'
    entries = db.execute(query, params).fetchall()
    return render_template('audit/log.html', entries=entries,
                           entity_type=entity_type)


# --- Error Handlers ---

@app.errorhandler(404)
def not_found(e):
    return render_template('base.html', error_title='404',
                           error_message='Page not found.'), 404


@app.errorhandler(413)
def payload_too_large(e):
    limit = attachment_store.MAX_BYTES // (1024 * 1024)
    return render_template('base.html', error_title='413',
                           error_message=f'That file is larger than {limit} MB.'), 413


@app.errorhandler(500)
def server_error(e):
    return render_template('base.html', error_title='500',
                           error_message='Internal server error.'), 500


if __name__ == '__main__':
    app.run(debug=True, port=5000)
