import locale

from app.validation.validation import Validation

# Set German locale with fallback for different operating systems
try:
    # Try Windows German locale first
    locale.setlocale(locale.LC_ALL, 'German_Germany.1252')
except locale.Error:
    try:
        # Try Unix/Linux German locale
        locale.setlocale(locale.LC_ALL, 'de_DE.UTF-8')
    except locale.Error:
        try:
            # Try shorter German locale
            locale.setlocale(locale.LC_ALL, 'de_DE')
        except locale.Error:
            # Fall back to system default
            locale.setlocale(locale.LC_ALL, '')

OPTIONAL_FIELDS = {
    'accommodation_name', 'accommodation_place', 'accommodation_costs', 'accommodation_link',
    'accommodation_latitude', 'accommodation_longitude', 'unconvertedAmount',
    'scheduled_start_time', 'scheduled_end_time',
}


class StageValidation(Validation):
  def __init__(self):
    super().__init__()


  @staticmethod
  def validate_stage(stage, other_stages, other_stages_costs, journey_costs, assigned_titles, journey, old_stage=None):
        """
        Validates the form values of a new stage, or of ``old_stage`` when it is updated.

        ``other_stages`` and ``other_stages_costs`` are the journey's other stages
        and their costs: all stages together must fit into the journey's duration
        and budget. Returns the form values with errors and whether they are valid.
        """
        for key, value in stage.items():
            if key not in OPTIONAL_FIELDS and (value['value'] == "" or value['value'] is None):
                value['errors'].append('Input is required')
                stage[key]['isValid'] = False

        title_val = StageValidation().validate_string(stage['title']['value'], min_length=3, max_length=50)
        if title_val:
            stage['title']['errors'].append(f", {title_val}")
            stage['title']['isValid'] = False

        # On update the stage's own title is part of assigned_titles, so it only counts as a duplicate if it changed.
        assigned_title_val = StageValidation().validate_title(stage['title']['value'], assigned_titles)
        title_changed = old_stage is None or stage['title']['value'] != old_stage.title
        if assigned_title_val and title_changed:
            stage['title']['errors'].append(f", {assigned_title_val}")
            stage['title']['isValid'] = False

        journey_countries = journey.countries.split(', ')
        if stage['country']['value'] and stage['country']['value'] not in journey_countries:
            stage['country']['errors'].append(", Country is not part of the journey")
            stage['country']['isValid'] = False

        duration_days_raw = stage['duration_days']['value']
        duration_days_val = StageValidation().validate_duration_days(duration_days_raw)
        if duration_days_val:
            stage['duration_days']['errors'].append(f", {duration_days_val}")
            stage['duration_days']['isValid'] = False
        else:
            duration_days = int(duration_days_raw)
            stage_duration_val = StageValidation().validate_stage_duration(
                journey.duration_days, [other.duration_days for other in other_stages] + [duration_days]
            )
            if stage_duration_val:
                stage['duration_days']['errors'].append(f", {stage_duration_val}")
                stage['duration_days']['isValid'] = False

        if stage['accommodation_place']['value'] != "":
            acc_place_val = StageValidation().validate_string(stage['accommodation_place']['value'], max_length=50)
            if acc_place_val:
                stage['accommodation_place']['errors'].append(f", {acc_place_val}")
                stage['accommodation_place']['isValid'] = False

        if stage['accommodation_link']['value'] != "":
            acc_link_val = StageValidation().validate_hyperlink(stage['accommodation_link']['value'])
            if acc_link_val:
                stage['accommodation_link']['errors'].append(f", {acc_link_val}")
                stage['accommodation_link']['isValid'] = False

        if stage['accommodation_costs']['value'] != "":
            acc_costs_val = StageValidation().validate_amount(stage['accommodation_costs']['value'])
            if acc_costs_val:
                stage['accommodation_costs']['errors'].append(f", {acc_costs_val}")
                stage['accommodation_costs']['isValid'] = False

        money_val = StageValidation().validate_amount(stage['budget']['value'])
        if money_val:
            stage['budget']['errors'].append(f", {money_val}")
            stage['budget']['isValid'] = False
        else:
            budget = float(stage['budget']['value'])
            stages_budget = budget + sum(other_costs.budget for other_costs in other_stages_costs if other_costs is not None)
            if stages_budget > journey_costs.budget:
                max_available_money = journey_costs.budget - stages_budget + budget
                max_available_money_str = locale.currency(max_available_money, grouping=True)
                stage['budget']['errors'].append(f", Max available amount for journey: {max_available_money_str}")
                stage['budget']['isValid'] = False

        is_valid = not any(value.get('errors') for value in stage.values())
        return stage, is_valid
