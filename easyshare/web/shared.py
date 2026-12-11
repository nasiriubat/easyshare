"""Shared with me: what the signed-in person can open because a link names their address.

It is the only page a guest account has. People who can upload see it too, when something
was shared with them. Opening an item goes through the link itself, so every rule of that
link (end date, view or download, PIN, revocation) applies exactly as for anyone else."""
from __future__ import annotations

from flask import Blueprint, g, render_template

from ..services import shares
from .hooks import cfg, login_required

bp = Blueprint("shared", __name__)


@bp.route("/shared")
@login_required
def index():
    rows = shares.shared_with(g.user, cfg())
    return render_template("admin/shared.html", rows=rows)
