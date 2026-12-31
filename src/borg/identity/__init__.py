# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""BORG IDENTITY (#51): users, roles, object-level authorization, supervised
training sessions and resource leases. Simulation only; never a TX permission
(ADR-0007, docs/IDENTITY.md)."""
from .model import (CallsignAssignment, CallsignKind, Credential, IdentityError,  # noqa: F401
                    IdentityStore, LicenceClass, LicenceRecord, Role, TrainingAuthorization, User)
from .authz import (Decision, Resource, STATION, authorize, entry_owner,  # noqa: F401
                    export_log, readable_entries)
from .lease import Lease, LeaseConflict, LeaseDenied, LeaseError, LeaseManager  # noqa: F401
from .assignment import AssignmentCheck  # noqa: F401
from . import session  # noqa: F401
