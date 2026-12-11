from rest_framework import serializers

from .models import Expense, ExpenseCategory


class ExpenseCategorySerializer(serializers.ModelSerializer):
    class Meta:
        model = ExpenseCategory
        fields = ["id", "name", "description", "created_at"]
        read_only_fields = ["id", "created_at"]


class ExpenseSerializer(serializers.ModelSerializer):
    # Read-only convenience field so the frontend never has to do a second
    # lookup just to show a category name in the table.
    category_name = serializers.CharField(source="category.name", read_only=True)

    class Meta:
        model = Expense
        fields = [
            "id",
            "title",
            "amount",
            "category",
            "category_name",
            "date",
            "vendor",
            "payment_method",
            "notes",
            "created_by",
            "created_at",
            "updated_at",
        ]
        read_only_fields = ["id", "category_name", "created_by", "created_at", "updated_at"]

    def validate_category(self, category):
        request = self.context.get("request")
        restaurant = getattr(request, "restaurant", None) if request else None
        if restaurant and category.restaurant_id != restaurant.id:
            raise serializers.ValidationError("That category doesn't belong to this restaurant.")
        return category