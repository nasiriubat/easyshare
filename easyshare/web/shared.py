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
    recent = shares.recent_for(g.user)
    names = {share.id: (share.folder if share.folder_id else share.artifact).name for share, _recipient in rows}
    return render_template("admin/shared.html", rows=rows, recent=[e for e in recent if e.share_id in names], names=names)
