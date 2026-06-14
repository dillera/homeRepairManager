from flask import (Flask, render_template, request, redirect,
                     url_for, flash, abort, session)
from auth import AuthConfigError, SupabaseAuthService
from models import get_db, init_db, log_audit, log_changes
from datetime import datetime
import os

INSTANCE_PATH = os.environ.get('FLASK_INSTANCE_PATH')
app = Flask(__name__, instance_path=INSTANCE_PATH) if INSTANCE_PATH else Flask(__name__)
app.config['SECRET_KEY'] = os.environ.get(
    'SECRET_KEY',
    'dev-secret-change-in-production'
)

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


@app.context_processor
def inject_constants():
    return dict(
        categories=CATEGORIES,
        statuses=STATUSES,
        priorities=PRIORITIES,
        status_colors=STATUS_COLORS,
        priority_colors=PRIORITY_COLORS,
        category_map=CATEGORY_MAP,
        current_user=session.get('user'),
    )


@app.before_request
def require_login():
    allowed_endpoints = {'login', 'auth_callback', 'logout', 'static'}
    if request.endpoint in allowed_endpoints:
        return None
    if session.get('user'):
        return None
    return redirect(url_for('login', next=request.full_path.rstrip('?')))


@app.route('/login')
def login():
    next_url = request.args.get('next') or url_for('dashboard')
    callback_url = url_for('auth_callback', next=next_url, _external=True)
    try:
        return redirect(auth_service.build_google_login_url(callback_url))
    except AuthConfigError as exc:
        flash(str(exc), 'danger')
        return render_template('login.html'), 500


@app.route('/auth/callback')
def auth_callback():
    code = request.args.get('code')
    next_url = request.args.get('next') or url_for('dashboard')
    if not code:
        flash('Login failed. Please try again.', 'danger')
        return redirect(url_for('login'))
    try:
        session['user'] = auth_service.exchange_code_for_user(code)
    except AuthConfigError as exc:
        flash(str(exc), 'danger')
        return redirect(url_for('login'))
    flash('Signed in successfully.', 'success')
    return redirect(next_url)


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
    stats = {
        'properties': db.execute('SELECT COUNT(*) FROM property').fetchone()[0],
        'active': db.execute("SELECT COUNT(*) FROM project WHERE status = 'in_progress'").fetchone()[0],
        'completed': db.execute("SELECT COUNT(*) FROM project WHERE status = 'completed'").fetchone()[0],
        'total_spend': db.execute("SELECT COALESCE(SUM(cost), 0) FROM project WHERE status != 'cancelled'").fetchone()[0],
    }
    recent_projects = db.execute('''
        SELECT p.*, pr.name as property_name, v.name as vendor_name
        FROM project p
        JOIN property pr ON p.property_id = pr.id
        LEFT JOIN vendor v ON p.vendor_id = v.id
        ORDER BY p.updated_at DESC LIMIT 5
    ''').fetchall()
    active_projects = db.execute('''
        SELECT p.*, pr.name as property_name, v.name as vendor_name
        FROM project p
        JOIN property pr ON p.property_id = pr.id
        LEFT JOIN vendor v ON p.vendor_id = v.id
        WHERE p.status = 'in_progress'
        ORDER BY
            CASE p.priority
                WHEN 'urgent' THEN 0
                WHEN 'high' THEN 1
                WHEN 'medium' THEN 2
                WHEN 'low' THEN 3
            END,
            p.date_start DESC
    ''').fetchall()
    recent_audit = db.execute('''
        SELECT * FROM audit_log ORDER BY timestamp DESC LIMIT 10
    ''').fetchall()
    return render_template('index.html', stats=stats,
                           recent_projects=recent_projects,
                           active_projects=active_projects,
                           recent_audit=recent_audit)


# --- Properties ---

@app.route('/properties')
def property_list():
    db = get_db()
    properties = db.execute('''
        SELECT pr.*,
            COUNT(pj.id) as project_count,
            SUM(CASE WHEN pj.status = 'in_progress' THEN 1 ELSE 0 END) as active_count,
            COALESCE(SUM(pj.cost), 0) as total_spend
        FROM property pr
        LEFT JOIN project pj ON pj.property_id = pr.id
        GROUP BY pr.id
        ORDER BY pr.name
    ''').fetchall()
    return render_template('properties/list.html', properties=properties)


@app.route('/properties/new', methods=['GET', 'POST'])
def property_create():
    if request.method == 'POST':
        name = request.form.get('name', '').strip()
        address = request.form.get('address', '').strip()
        if not name or not address:
            flash('Name and address are required.', 'danger')
            return render_template('properties/form.html', prop=request.form)
        db = get_db()
        cursor = db.execute(
            '''INSERT INTO property (name, address, city, state, zip_code, notes)
               VALUES (?, ?, ?, ?, ?, ?)''',
            (name, address,
             request.form.get('city', '').strip(),
             request.form.get('state', '').strip(),
             request.form.get('zip_code', '').strip(),
             request.form.get('notes', '').strip())
        )
        db.commit()
        log_audit('property', cursor.lastrowid, 'created',
                  summary=f'Property "{name}" created')
        flash(f'Property "{name}" created.', 'success')
        return redirect(url_for('property_detail', id=cursor.lastrowid))
    return render_template('properties/form.html', prop=None)


@app.route('/properties/<int:id>')
def property_detail(id):
    db = get_db()
    prop = db.execute('SELECT * FROM property WHERE id = ?', (id,)).fetchone()
    if not prop:
        abort(404)
    projects = db.execute('''
        SELECT p.*, v.name as vendor_name
        FROM project p
        LEFT JOIN vendor v ON p.vendor_id = v.id
        WHERE p.property_id = ?
        ORDER BY
            CASE p.status
                WHEN 'in_progress' THEN 0
                WHEN 'planned' THEN 1
                WHEN 'completed' THEN 2
                WHEN 'cancelled' THEN 3
            END,
            p.date_start DESC
    ''', (id,)).fetchall()
    audit = db.execute('''
        SELECT a.* FROM audit_log a
        WHERE (a.entity_type = 'project' AND a.entity_id IN
               (SELECT id FROM project WHERE property_id = ?))
        OR (a.entity_type = 'property' AND a.entity_id = ?)
        ORDER BY a.timestamp DESC LIMIT 50
    ''', (id, id)).fetchall()
    total_spend = sum(p['cost'] for p in projects if p['cost'])
    return render_template('properties/detail.html', prop=prop,
                           projects=projects, audit=audit,
                           total_spend=total_spend)


@app.route('/properties/<int:id>/edit', methods=['GET', 'POST'])
def property_edit(id):
    db = get_db()
    prop = db.execute('SELECT * FROM property WHERE id = ?', (id,)).fetchone()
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
        log_changes('property', id, prop, new_data,
                     ['name', 'address', 'city', 'state', 'zip_code', 'notes'])
        db.execute(
            '''UPDATE property SET name=?, address=?, city=?, state=?,
               zip_code=?, notes=?, updated_at=CURRENT_TIMESTAMP
               WHERE id=?''',
            (new_data['name'], new_data['address'], new_data['city'],
             new_data['state'], new_data['zip_code'], new_data['notes'], id)
        )
        db.commit()
        flash(f'Property "{name}" updated.', 'success')
        return redirect(url_for('property_detail', id=id))
    return render_template('properties/form.html', prop=prop)


@app.route('/properties/<int:id>/delete', methods=['POST'])
def property_delete(id):
    db = get_db()
    prop = db.execute('SELECT * FROM property WHERE id = ?', (id,)).fetchone()
    if not prop:
        abort(404)
    db.execute('DELETE FROM property WHERE id = ?', (id,))
    db.commit()
    log_audit('property', id, 'deleted',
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
        LEFT JOIN project p ON p.vendor_id = v.id
        GROUP BY v.id
        ORDER BY v.name
    ''').fetchall()
    return render_template('vendors/list.html', vendors=vendors)


@app.route('/vendors/new', methods=['GET', 'POST'])
def vendor_create():
    if request.method == 'POST':
        name = request.form.get('name', '').strip()
        if not name:
            flash('Vendor name is required.', 'danger')
            return render_template('vendors/form.html', vendor=request.form)
        db = get_db()
        cursor = db.execute(
            '''INSERT INTO vendor (name, phone, email, specialty, website, notes)
               VALUES (?, ?, ?, ?, ?, ?)''',
            (name,
             request.form.get('phone', '').strip(),
             request.form.get('email', '').strip(),
             request.form.get('specialty', '').strip(),
             request.form.get('website', '').strip(),
             request.form.get('notes', '').strip())
        )
        db.commit()
        log_audit('vendor', cursor.lastrowid, 'created',
                  summary=f'Vendor "{name}" created')
        flash(f'Vendor "{name}" created.', 'success')
        return redirect(url_for('vendor_list'))
    return render_template('vendors/form.html', vendor=None)


@app.route('/vendors/<int:id>/edit', methods=['GET', 'POST'])
def vendor_edit(id):
    db = get_db()
    vendor = db.execute('SELECT * FROM vendor WHERE id = ?', (id,)).fetchone()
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
        log_changes('vendor', id, vendor, new_data,
                     ['name', 'phone', 'email', 'specialty', 'website', 'notes'])
        db.execute(
            '''UPDATE vendor SET name=?, phone=?, email=?, specialty=?,
               website=?, notes=?, updated_at=CURRENT_TIMESTAMP
               WHERE id=?''',
            (new_data['name'], new_data['phone'], new_data['email'],
             new_data['specialty'], new_data['website'], new_data['notes'], id)
        )
        db.commit()
        flash(f'Vendor "{name}" updated.', 'success')
        return redirect(url_for('vendor_list'))
    return render_template('vendors/form.html', vendor=vendor)


@app.route('/vendors/<int:id>/delete', methods=['POST'])
def vendor_delete(id):
    db = get_db()
    vendor = db.execute('SELECT * FROM vendor WHERE id = ?', (id,)).fetchone()
    if not vendor:
        abort(404)
    db.execute('UPDATE project SET vendor_id = NULL WHERE vendor_id = ?', (id,))
    db.execute('DELETE FROM vendor WHERE id = ?', (id,))
    db.commit()
    log_audit('vendor', id, 'deleted',
              summary=f'Vendor "{vendor["name"]}" deleted')
    flash(f'Vendor "{vendor["name"]}" deleted.', 'warning')
    return redirect(url_for('vendor_list'))


# --- Projects ---

@app.route('/projects')
def project_list():
    db = get_db()
    status_filter = request.args.get('status', '')
    category_filter = request.args.get('category', '')
    property_filter = request.args.get('property_id', '')

    query = '''
        SELECT p.*, pr.name as property_name, v.name as vendor_name
        FROM project p
        JOIN property pr ON p.property_id = pr.id
        LEFT JOIN vendor v ON p.vendor_id = v.id
        WHERE 1=1
    '''
    params = []
    if status_filter:
        query += ' AND p.status = ?'
        params.append(status_filter)
    if category_filter:
        query += ' AND p.category = ?'
        params.append(category_filter)
    if property_filter:
        query += ' AND p.property_id = ?'
        params.append(int(property_filter))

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
    properties = db.execute('SELECT id, name FROM property ORDER BY name').fetchall()
    return render_template('projects/list.html', projects=projects,
                           properties=properties,
                           status_filter=status_filter,
                           category_filter=category_filter,
                           property_filter=property_filter)


@app.route('/projects/new', methods=['GET', 'POST'])
def project_create():
    db = get_db()
    if request.method == 'POST':
        title = request.form.get('title', '').strip()
        property_id = request.form.get('property_id')
        category = request.form.get('category', 'general')
        if not title or not property_id:
            flash('Title and property are required.', 'danger')
            properties = db.execute('SELECT id, name FROM property ORDER BY name').fetchall()
            vendors = db.execute('SELECT id, name FROM vendor ORDER BY name').fetchall()
            return render_template('projects/form.html', project=request.form,
                                   properties=properties, vendors=vendors)
        cost_str = request.form.get('cost', '').strip()
        cost = float(cost_str) if cost_str else None
        vendor_id = request.form.get('vendor_id') or None
        if vendor_id:
            vendor_id = int(vendor_id)

        cursor = db.execute(
            '''INSERT INTO project (property_id, vendor_id, title, description,
               category, status, cost, date_start, date_end, priority, notes)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)''',
            (int(property_id), vendor_id, title,
             request.form.get('description', '').strip(),
             category,
             request.form.get('status', 'planned'),
             cost,
             request.form.get('date_start', '').strip() or None,
             request.form.get('date_end', '').strip() or None,
             request.form.get('priority', 'medium'),
             request.form.get('notes', '').strip())
        )
        db.commit()
        log_audit('project', cursor.lastrowid, 'created',
                  summary=f'Project "{title}" created')
        flash(f'Project "{title}" created.', 'success')
        return redirect(url_for('project_detail', id=cursor.lastrowid))

    properties = db.execute('SELECT id, name FROM property ORDER BY name').fetchall()
    vendors = db.execute('SELECT id, name FROM vendor ORDER BY name').fetchall()
    pre_property = request.args.get('property_id', '')
    return render_template('projects/form.html', project=None,
                           properties=properties, vendors=vendors,
                           pre_property=pre_property)


@app.route('/projects/<int:id>')
def project_detail(id):
    db = get_db()
    project = db.execute('''
        SELECT p.*, pr.name as property_name, pr.id as prop_id,
               v.name as vendor_name, v.phone as vendor_phone,
               v.email as vendor_email
        FROM project p
        JOIN property pr ON p.property_id = pr.id
        LEFT JOIN vendor v ON p.vendor_id = v.id
        WHERE p.id = ?
    ''', (id,)).fetchone()
    if not project:
        abort(404)
    audit = db.execute('''
        SELECT * FROM audit_log
        WHERE entity_type = 'project' AND entity_id = ?
        ORDER BY timestamp DESC
    ''', (id,)).fetchall()
    return render_template('projects/detail.html', project=project, audit=audit)


@app.route('/projects/<int:id>/edit', methods=['GET', 'POST'])
def project_edit(id):
    db = get_db()
    project = db.execute('SELECT * FROM project WHERE id = ?', (id,)).fetchone()
    if not project:
        abort(404)
    if request.method == 'POST':
        title = request.form.get('title', '').strip()
        property_id = request.form.get('property_id')
        if not title or not property_id:
            flash('Title and property are required.', 'danger')
            properties = db.execute('SELECT id, name FROM property ORDER BY name').fetchall()
            vendors = db.execute('SELECT id, name FROM vendor ORDER BY name').fetchall()
            return render_template('projects/form.html', project=request.form,
                                   properties=properties, vendors=vendors)
        cost_str = request.form.get('cost', '').strip()
        cost = float(cost_str) if cost_str else None
        vendor_id = request.form.get('vendor_id') or None
        if vendor_id:
            vendor_id = int(vendor_id)

        new_data = {
            'property_id': int(property_id),
            'vendor_id': vendor_id,
            'title': title,
            'description': request.form.get('description', '').strip(),
            'category': request.form.get('category', 'general'),
            'status': request.form.get('status', 'planned'),
            'cost': cost,
            'date_start': request.form.get('date_start', '').strip() or None,
            'date_end': request.form.get('date_end', '').strip() or None,
            'priority': request.form.get('priority', 'medium'),
            'notes': request.form.get('notes', '').strip(),
        }
        log_changes('project', id, project, new_data,
                     ['title', 'description', 'category', 'status', 'cost',
                      'date_start', 'date_end', 'priority', 'notes',
                      'vendor_id', 'property_id'])
        db.execute(
            '''UPDATE project SET property_id=?, vendor_id=?, title=?,
               description=?, category=?, status=?, cost=?, date_start=?,
               date_end=?, priority=?, notes=?, updated_at=CURRENT_TIMESTAMP
               WHERE id=?''',
            (new_data['property_id'], new_data['vendor_id'], new_data['title'],
             new_data['description'], new_data['category'], new_data['status'],
             new_data['cost'], new_data['date_start'], new_data['date_end'],
             new_data['priority'], new_data['notes'], id)
        )
        db.commit()
        flash(f'Project "{title}" updated.', 'success')
        return redirect(url_for('project_detail', id=id))

    properties = db.execute('SELECT id, name FROM property ORDER BY name').fetchall()
    vendors = db.execute('SELECT id, name FROM vendor ORDER BY name').fetchall()
    return render_template('projects/form.html', project=project,
                           properties=properties, vendors=vendors)


@app.route('/projects/<int:id>/delete', methods=['POST'])
def project_delete(id):
    db = get_db()
    project = db.execute('SELECT * FROM project WHERE id = ?', (id,)).fetchone()
    if not project:
        abort(404)
    property_id = project['property_id']
    db.execute('DELETE FROM project WHERE id = ?', (id,))
    db.commit()
    log_audit('project', id, 'deleted',
              summary=f'Project "{project["title"]}" deleted')
    flash(f'Project "{project["title"]}" deleted.', 'warning')
    return redirect(url_for('property_detail', id=property_id))


@app.route('/projects/<int:id>/status', methods=['POST'])
def project_status_update(id):
    db = get_db()
    project = db.execute('SELECT * FROM project WHERE id = ?', (id,)).fetchone()
    if not project:
        abort(404)
    new_status = request.form.get('status')
    if new_status not in STATUSES:
        abort(400)
    old_status = project['status']
    if old_status != new_status:
        log_audit('project', id, 'status_changed',
                  field_name='status', old_value=old_status, new_value=new_status,
                  summary=f'Status changed from "{old_status}" to "{new_status}"')
        db.execute(
            'UPDATE project SET status=?, updated_at=CURRENT_TIMESTAMP WHERE id=?',
            (new_status, id)
        )
        db.commit()
        flash(f'Project status updated to {new_status.replace("_", " ").title()}.', 'success')
    return redirect(request.referrer or url_for('project_detail', id=id))


# --- Audit Log ---

@app.route('/audit')
def audit_log_view():
    db = get_db()
    entity_type = request.args.get('entity_type', '')
    query = 'SELECT * FROM audit_log WHERE 1=1'
    params = []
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


@app.errorhandler(500)
def server_error(e):
    return render_template('base.html', error_title='500',
                           error_message='Internal server error.'), 500


if __name__ == '__main__':
    app.run(debug=True, port=5000)
