import re
from datetime import date, datetime
from typing import Any, TypedDict


class FormField(TypedDict):
  """A single form value as sent by the frontend."""
  value: Any
  errors: list[str]
  isValid: bool


def format_euro(amount: float) -> str:
  """
  Formats an amount the German way, e.g. ``4300`` as ``"4.300,00 €"``.

  Independent of the system locale: servers often only have the "C" locale,
  in which ``locale.currency`` raises a ValueError.
  """
  formatted = f"{amount:,.2f}"  # 4,300.00
  return formatted.replace(",", "_").replace(".", ",").replace("_", ".") + " €"


class Validation:
  def __init__(self):
    self.error_list = []
    self.current_date_string = datetime.now().strftime(
        '%d.%m.%Y'
    )
    self.current_date_time_string = datetime.now().strftime(
        '%d.%m.%Y %H:%M'
    )
    
  def __return_feedback(self):    
    if len(self.error_list) == 0:
      return False
    elif len(self.error_list) == 1:
      return self.error_list[0]
    elif len(self.error_list) > 1:
      return ', '.join(self.error_list)
  
  
  def validate_string(self, value: str, min_length: int = 1, max_length: int = 250) -> bool | None | str:    
    if not value:
      return self.__return_feedback()
    elif len(value.strip()) < min_length:
      self.error_list.append(f'Min length is {min_length}')
    elif len(value.strip()) > max_length:
      self.error_list.append(f'Max length is {min_length}')
    
    return self.__return_feedback()


  def validate_title(self, title: str, assigned_titles: list) -> bool | None | str:
    if title in assigned_titles:
      self.error_list.append('Stage title already assigned')
      
    return self.__return_feedback()
    
    
  def validate_date_time(self, value: str, min_date_time: str | None = None) -> bool | None | str:
    try:
      datetime.strptime(value, '%d.%m.%Y %H:%M')
    except (TypeError , ValueError):
      self.error_list.append('Required format: DD.MM.YYYY HH:MM')
    else:
      if not min_date_time:
        min_date_time = self.current_date_time_string
        
      if datetime.strptime(value, '%d.%m.%Y %H:%M') < datetime.strptime(min_date_time, '%d.%m.%Y %H:%M'):
        self.error_list.append("Can't be earlier than now")
    
    return self.__return_feedback()
    
  
  def validate_date(self, value: str, min_date: str | None = None) -> bool | None | str:
    try:
      datetime.strptime(value, '%d.%m.%Y')
    except (TypeError , ValueError):
      return self.__return_feedback()
    else:
      if not min_date:
        min_date = self.current_date_string
        
      if datetime.strptime(value, '%d.%m.%Y') < datetime.strptime(min_date, '%d.%m.%Y'):
        self.error_list.append("Can't be earlier than now")
    return self.__return_feedback()
  
  
  def compare_date_times(self, start_date_time: str, end_date_time: str) -> bool | None |str:      
      try:
        datetime.strptime(start_date_time, '%d.%m.%Y %H:%M')
        datetime.strptime(end_date_time, '%d.%m.%Y %H:%M')
      except (TypeError , ValueError):
        return self.__return_feedback()
      else:
        if datetime.strptime(start_date_time, '%d.%m.%Y %H:%M') > datetime.strptime(end_date_time, '%d.%m.%Y %H:%M'):
          self.error_list.append("Can't be later than end date")
          
        return self.__return_feedback()
      
  def compare_dates(self, start_date: str, end_date: str) -> bool | None | str:
    try:
      datetime.strptime(start_date, '%d.%m.%Y')
      datetime.strptime(end_date, '%d.%m.%Y')
    except (TypeError , ValueError):
      return self.__return_feedback()
    else:
      if datetime.strptime(start_date, '%d.%m.%Y') > datetime.strptime(end_date, '%d.%m.%Y'):
        self.error_list.append("Can't be later than end date")
      
      return self.__return_feedback()
    
    
  def check_for_overlap(self, new_date: str, existing_start_date: date, existing_end_date: date, overlap_superior_name: str) -> bool | None | str:
    try:
      new_date_datetime = datetime.strptime(new_date, '%d.%m.%Y')
    except (TypeError , ValueError):
      return self.__return_feedback()
    else:
      if new_date_datetime >= existing_start_date and new_date_datetime <= existing_end_date:
        self.error_list.append(f'Overlaps with "{overlap_superior_name}"')
    return self.__return_feedback()


  def check_for_inferior_collision(self, new_date: str, inferior_start_date: date, inferior_end_date: date, inferior_name: str) -> bool | None | str:
    try:
      new_date_datetime = datetime.strptime(new_date, '%d.%m.%Y')
    except (TypeError , ValueError):
      self.error_list.append('Error with inferior collision check occured')
    else:
      if new_date_datetime > inferior_start_date and new_date_datetime < inferior_end_date:
        self.error_list.append(f'Collides with "{inferior_name}"')
    return self.__return_feedback()


  def validate_amount(self, amount: float):
    try:
      amount = float(amount)
    except ValueError:
      self.error_list.append('Invalid amount format')
      return self.__return_feedback()
     
    if amount < 0:
      self.error_list.append('Amount cannot be negative')
    
    return self.__return_feedback()
  
  def validate_duration_days(self, duration_days: int):
    try:
        duration_days = int(duration_days)
    except (TypeError, ValueError):
        self.error_list.append(
            'Invalid duration days format'
        )
        return self.__return_feedback()

    if duration_days < 1:
        self.error_list.append(
            'Duration days must be at least 1'
        )

    return self.__return_feedback()


  def validate_stage_duration(
      self,
      superior_duration: int,
      inferior_durations: list
  ):
      """
      Checks that the stages fit into the journey. Consecutive stages share
      their travel day (the departure day of one is the arrival day of the
      next), so n stages cover the sum of their durations minus n - 1 days.
      """
      try:
          superior_duration = int(superior_duration)
          durations = [int(duration) for duration in inferior_durations]
          inferior_duration_sum = sum(durations) - max(len(durations) - 1, 0)

      except (TypeError, ValueError):
          self.error_list.append(
              'Invalid stage duration format'
          )
          return self.__return_feedback()

      if superior_duration < inferior_duration_sum:
          self.error_list.append(
              'Superior stage duration exceeded'
          )

      return self.__return_feedback()
    
  def validate_email(self, email:str):
    regex = r'\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Z|a-z]{2,7}\b'
    if(not re.fullmatch(regex, email)):
        self.error_list.append("Invalid Email")
    
    return self.__return_feedback()


  def validate_password(self, password:str, min_length:int = 6, max_length:int = 20):
    if len(password) < min_length:
      self.error_list.append(f'Min length is {min_length}')
      
    if len(password) > max_length:
      self.error_list.append(f'Max length is {max_length}')
      
    if(not re.match(r'(.*?[A-Z])', password)):
      self.error_list.append("Must contain one uppercase letter")
      
    if(not re.match(r'(.*?[a-z])', password)):
      self.error_list.append("Must contain one lowercase letter")
      
    if(not re.match(r'(.*?[0-9])', password)):
      self.error_list.append("Must contain one digit")
      
    if(not re.match(r"(.*?[!\?\(\)\[\]@#$%^&*])", password)):
      self.error_list.append("Must contain one special character")
    
    return self.__return_feedback()


  def validate_hyperlink(self, hyperlink:str):
    regex = r'(http|https)://[a-zA-Z0-9\-.]+\.[a-zA-Z]{2,}(\/\S*)?'
    if(not re.fullmatch(regex, hyperlink)):
        self.error_list.append("Invalid Hyperlink")
    
    return self.__return_feedback()


  def validate_spendings_category(self, category:str):
    if category not in ['Transportation', 'Acommodation', 'Activities', 'Dine out', 'Basic needs', 'Souvenirs', 'Other']:
      self.error_list.append('Invalid category')
    
    return self.__return_feedback()


  def validate_transportation_type(self, type:str):
    if type not in ['Bus', 'Car', 'Boat', 'Plane', 'Train', 'Other']:
      self.error_list.append('Invalid transportation type')      
    
    return self.__return_feedback()


  def validate_coordinates(self, latitude: FormField, longitude: FormField) -> bool | str | None:
    try:
        float(latitude['value'])
        float(longitude['value'])
    except (TypeError, ValueError, KeyError):
        self.error_list.append('No location picked')

    return self.__return_feedback()
