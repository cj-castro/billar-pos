"""GET /api/v1/team-bonus/week -- the staff's "Meta de la semana" screen.

Open to every logged-in role: it shows only the week's sales, tips and bonus,
never costs, cash or margins.
"""
from flask import Blueprint, jsonify
from flask_jwt_extended import jwt_required

from ..services import team_bonus_svc

team_bonus_bp = Blueprint('team_bonus', __name__)


@team_bonus_bp.route('/week', methods=['GET'])
@jwt_required()
def week():
    return jsonify(team_bonus_svc.week_status())
