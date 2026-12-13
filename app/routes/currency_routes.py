from flask import Blueprint, current_app, jsonify, request

from app.models import Currency
from app.routes.resource_access import get_user_currency
from app.routes.route_protection import token_required
from app.validation.currency_validation import CurrencyValidation
from db import db

currency_bp = Blueprint('currency', __name__)
    
@currency_bp.route('/add-currency', methods=['POST'])
@token_required
def create_currency(current_user):
    try:
        currency = request.get_json()
    except Exception:
        current_app.logger.exception("Unexpected error in create_currency")
        return jsonify({'error': 'Unknown error'}), 400 
        
    response, isValid = CurrencyValidation.validate_currency(currency=currency)
      
    if not isValid:
        return jsonify({'currencyFormValues': response}), 400
    
    try:
        # Create a new currency
        new_currency = Currency(
            code=currency['code']['value'],
            name=currency['name']['value'],
            symbol=currency['symbol']['value'],
            conversion_rate=float(currency['conversionRate']['value']),
            user_id=current_user
        )
        
        db.session.add(new_currency)
        db.session.commit()
        
        return '', 201
    except Exception:
        current_app.logger.exception("Unexpected error in create_currency")
        db.session.rollback()
        return jsonify({
            "error": "Internal server error"
        }), 500
    
    
@currency_bp.route('/update-currency/<int:currencyId>', methods=['POST'])
@token_required
def update_currency(current_user, currencyId):
    try:
        old_currency = get_user_currency(
            current_user,
            currencyId
        )
        if old_currency is None:
            return jsonify({'error': 'Currency not found'}), 404
        
        currency = request.get_json()
    except Exception:
        current_app.logger.exception("Unexpected error in update_currency")
        return jsonify({'error': 'Unknown error'}), 400
        
    response, isValid = CurrencyValidation.validate_currency(currency=currency)
    
    if not isValid:
        return jsonify({'currencyFormValues': response}), 400
        
    try:        
        # Update the currency
        db.session.execute(db.update(Currency).where(Currency.id == currencyId).values(
            code=currency['code']['value'],
            name=currency['name']['value'],
            symbol=currency['symbol']['value'],
            conversion_rate=float(currency['conversionRate']['value']),
            user_id=current_user
        ))
        db.session.commit()        
        
        return '', 200
    except Exception:
        current_app.logger.exception("Unexpected error in update_currency")
        db.session.rollback()
        return jsonify({
            "error": "Internal server error"
        }), 500
        
        
@currency_bp.route('/delete-currency/<int:currencyId>', methods=['DELETE'])
@token_required
def delete_currency(current_user, currencyId):
    try:
        currency_to_delete = get_user_currency(
                    current_user,
                    currencyId
                )
        if currency_to_delete is None:
            return jsonify({'error': 'Currency not found'}), 404
                
        db.session.delete(currency_to_delete)
        db.session.commit()
        
        return '', 200
    except Exception:
        current_app.logger.exception("Unexpected error in delete_currency")
        db.session.rollback()
        return jsonify({
            "error": "Internal server error"
        }), 500
    
  