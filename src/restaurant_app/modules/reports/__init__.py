"""Reports and analytics module for KAIRO Admin."""

from restaurant_app.modules.reports.routes import router as reports_router

__all__ = ["reports_router"]
from restaurant_app.modules.reports import analytics as analytics
from restaurant_app.modules.reports import shift_closure as shift_closure
