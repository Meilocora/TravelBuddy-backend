"""Exceptions raised by the service layer for expected failures."""


class ServiceError(Exception):
    """Base class for all expected service failures."""


class NotFoundError(ServiceError):
    """The requested resource does not exist or does not belong to the user."""


class ValidationFailed(ServiceError):
    """
    The submitted data did not pass validation.

    ``form_values`` holds the data as returned by the validator, including
    the error messages attached to the individual fields.
    """

    def __init__(self, form_values):
        super().__init__("Validation failed")
        self.form_values = form_values
