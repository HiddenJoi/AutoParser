import json
from hashlib import sha256

from .catalog import applies
from .config import AssignmentSheet, GradeSheet, Sources, grade_sections
from .sheets import identity_key, normalize_key
from .store import Database


def grade_signature(sheet: GradeSheet) -> str:
    fields = (sheet.spreadsheet, sheet.range, sheet.header_row, sheet.course, sheet.audience,
              sheet.student_column, sheet.group_column, sheet.anchors)
    if sheet.email_column:
        fields += (sheet.email_column,)
    return sha256(json.dumps(fields, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def manual_profiles(database: Database, user_id: int) -> list[AssignmentSheet | GradeSheet]:
    profiles = []
    for entry in database.manual_sheets(user_id):
        config = json.loads(entry['profile'])
        if entry['kind'] == 'assignments':
            profiles.append(AssignmentSheet(**config))
        else:
            profiles.extend(grade_sections(config))
    return profiles


def grade_profiles(database: Database, sources: Sources, user) -> list[GradeSheet]:
    if not user or not user['audience']:
        return []
    if user['sheet_mode'] == 'manual':
        return [sheet for sheet in manual_profiles(database, user['id']) if isinstance(sheet, GradeSheet)]
    return [sheet for sheet in sources.grade_sheets if applies(sheet.audience, user['audience'])]


def _name_keys(sheet: GradeSheet, fio: str) -> frozenset[str]:
    parts = normalize_key(fio).split()
    names = {' '.join(parts)}
    if len(parts) >= 2:
        if 'surname_given' in sheet.student_name_variants:
            names.add(' '.join(parts[:2]))
        if 'given_surname' in sheet.student_name_variants:
            names.add(' '.join(reversed(parts[:2])))
    return frozenset(map(identity_key, names))


def automatic_grade_identity(sheet: GradeSheet, sources: Sources, user) -> tuple[frozenset[str], str, str | None] | None:
    if not user['google_sub'] or not user['google_email'] or not user['fio'] or not user['audience']:
        return None
    audience = user['audience']
    fio = normalize_key(user['fio'])
    email = normalize_key(user['google_email'])
    keys = _name_keys(sheet, fio)
    if sheet.email_column:
        return keys, audience, email
    if sheet.student_full_name and not sheet.id.startswith('user-'):
        has_group = bool(sheet.group_column or sheet.group_block_column)
        for student in sources.roster:
            if (normalize_key(student.email) == email and normalize_key(student.fio) == fio
                    and (applies(student.audience, audience) or applies(audience, student.audience))
                    and (has_group or sheet.audience.split('-')[0] == audience.split('-')[0])):
                # A group-wide tab cannot tell apart two namesakes in different subgroups.
                for other in sources.roster:
                    if (other is not student and other.audience.split('-')[0] == audience.split('-')[0]
                            and (not has_group or applies(other.audience, audience)
                                 or applies(audience, other.audience))
                            and keys & _name_keys(sheet, other.fio)):
                        return None
                return keys, audience, None
    return None


def grade_identity(database: Database, sources: Sources, sheet: GradeSheet, user, *, personal_owner_id: int | None = None):
    owner = user['id'] == personal_owner_id
    if not user['audience'] or not (owner or user['credential']):
        return None
    verified = user['verified_audience']
    if (verified and applies(sheet.audience, verified)
            and (applies(verified, user['audience']) or applies(user['audience'], verified))):
        if key := database.grade_match(sheet.id, grade_signature(sheet), user['id']):
            return key, verified, None
    if owner and user['fio'] and sheet.student_full_name:
        return _name_keys(sheet, user['fio']), user['audience'], None
    return automatic_grade_identity(sheet, sources, user)
