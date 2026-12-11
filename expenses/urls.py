from rest_framework.routers import DefaultRouter

from .views import ExpenseCategoryViewSet, ExpenseViewSet

router = DefaultRouter()
router.register("categories", ExpenseCategoryViewSet, basename="expense-category")
router.register("", ExpenseViewSet, basename="expense")

urlpatterns = router.urls

# In your project's root urls.py:
#   path("api/expenses/", include("expenses.urls")),
#
# Resulting endpoints:
#   GET/POST        /api/expenses/categories/
#   GET/PATCH/DELETE /api/expenses/categories/<id>/
#   GET/POST        /api/expenses/
#   GET/PATCH/DELETE /api/expenses/<id>/
#   GET             /api/expenses/summary/?period=today