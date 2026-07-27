"""Storage for files kept against a project or maintenance item.

Uploaded files are never trusted. The name on disk is generated, so nothing a
caller supplies can steer the write; the extension is checked against an
allowlist; and the type used to serve a file back is derived from that
extension rather than from anything the uploader sent.
"""

import os
import secrets

MAX_BYTES = 10 * 1024 * 1024

# Extension -> the type it is served back as. SVG and HTML are absent on
# purpose: both execute script in the browser, which would turn an upload into
# stored XSS against the owner's own session.
ALLOWED_TYPES = {
    'pdf': 'application/pdf',
    'png': 'image/png',
    'jpg': 'image/jpeg',
    'jpeg': 'image/jpeg',
    'gif': 'image/gif',
    'webp': 'image/webp',
    'heic': 'image/heic',
    'txt': 'text/plain',
    'md': 'text/plain',
    'csv': 'text/csv',
    'doc': 'application/msword',
    'docx': 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
    'xls': 'application/vnd.ms-excel',
    'xlsx': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    'odt': 'application/vnd.oasis.opendocument.text',
    'ods': 'application/vnd.oasis.opendocument.spreadsheet',
}

# Shown in the browser rather than downloaded. Everything else is sent as an
# attachment, so an unexpected type can never render in the page's origin.
INLINE_TYPES = {
    'application/pdf', 'image/png', 'image/jpeg', 'image/gif', 'image/webp',
}

KINDS = ['quote', 'invoice', 'receipt', 'photo', 'warranty', 'other']


class AttachmentError(ValueError):
    pass


def extension_of(filename):
    _, _, ext = (filename or '').rpartition('.')
    return ext.lower().strip()


def content_type_for(filename):
    return ALLOWED_TYPES.get(extension_of(filename))


def user_dir(instance_path, user_id):
    """Per-tenant directory. user_id comes from the identity provider, so it is
    hashed into a safe name rather than trusted as a path component."""
    safe = ''.join(c for c in str(user_id) if c.isalnum() or c in '-_')
    if not safe:
        raise AttachmentError('Cannot store files for an unidentified user.')
    return os.path.join(instance_path, 'uploads', safe)


def stored_path(instance_path, user_id, stored_name):
    """Absolute path of a stored file, refusing anything that escapes the
    tenant's own directory."""
    base = os.path.realpath(user_dir(instance_path, user_id))
    target = os.path.realpath(os.path.join(base, stored_name))
    if target != base and not target.startswith(base + os.sep):
        raise AttachmentError('Refusing to read outside the upload directory.')
    return target


def store(file_storage, instance_path, user_id):
    """Write an upload to disk. Returns the row fields describing it."""
    original = (file_storage.filename or '').strip()
    if not original:
        raise AttachmentError('No file was selected.')

    content_type = content_type_for(original)
    if not content_type:
        allowed = ', '.join(sorted(ALLOWED_TYPES))
        raise AttachmentError(f'That file type is not accepted. Allowed: {allowed}.')

    directory = user_dir(instance_path, user_id)
    os.makedirs(directory, exist_ok=True)

    stored_name = f'{secrets.token_hex(16)}.{extension_of(original)}'
    path = os.path.join(directory, stored_name)
    file_storage.save(path)

    size = os.path.getsize(path)
    if size == 0:
        os.remove(path)
        raise AttachmentError('That file is empty.')
    if size > MAX_BYTES:
        os.remove(path)
        raise AttachmentError(
            f'That file is larger than {MAX_BYTES // (1024 * 1024)} MB.'
        )

    return {
        'filename': os.path.basename(original)[:255],
        'stored_name': stored_name,
        'content_type': content_type,
        'size_bytes': size,
    }


def remove(instance_path, user_id, stored_name):
    """Delete a stored file. A missing file is not an error: the row is going
    away regardless, and refusing to delete it would strand the record."""
    try:
        os.remove(stored_path(instance_path, user_id, stored_name))
    except (OSError, AttachmentError):
        pass


def human_size(size_bytes):
    if size_bytes is None:
        return ''
    size = float(size_bytes)
    for unit in ('B', 'KB', 'MB'):
        if size < 1024 or unit == 'MB':
            return f'{size:.0f} {unit}' if unit == 'B' else f'{size:.1f} {unit}'
        size /= 1024
    return f'{size:.1f} MB'
