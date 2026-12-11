from rest_framework import serializers

from .models import Employee, WeekDay, WorkSchedule


class WorkScheduleSerializer(serializers.ModelSerializer):
    """
    Field names intentionally match the frontend's `WorkSchedule` TS type.
    Now includes `id`, `shiftName`, and `isDefault` to support multiple
    shifts per employee.
    """

    shiftName = serializers.CharField(source="shift_name", required=False, allow_blank=True, default="")
    isDefault = serializers.BooleanField(source="is_default", required=False, default=True)
    shiftStart = serializers.TimeField(source="shift_start", format="%H:%M")
    shiftEnd = serializers.TimeField(source="shift_end", format="%H:%M")
    hoursPerDay = serializers.DecimalField(
        source="hours_per_day",
        max_digits=4,
        decimal_places=2,
        coerce_to_string=False,
        read_only=True,
    )
    breakMinutes = serializers.IntegerField(source="break_minutes")
    workingDaysPerWeek = serializers.IntegerField(source="working_days_per_week")
    weeklyOffDays = serializers.ListField(
        source="weekly_off_days",
        child=serializers.ChoiceField(choices=WeekDay.choices),
        required=False,
    )

    daysOfWeek = serializers.ListField(
        source="days_of_week",
        child=serializers.ChoiceField(choices=WeekDay.choices),
        required=False,
        default=list,
    )
    payableMinutes = serializers.IntegerField(source="payable_minutes", read_only=True)
    crossesMidnight = serializers.BooleanField(source="crosses_midnight", read_only=True)

    class Meta:
        model = WorkSchedule
        fields = [
            "id",
            "shiftName",
            "isDefault",
            "shiftStart",
            "shiftEnd",
            "hoursPerDay",
            "breakMinutes",
            "workingDaysPerWeek",
            "weeklyOffDays",
            "daysOfWeek",
            "payableMinutes",
            "crossesMidnight",
        ]
        read_only_fields = ["id", "payableMinutes", "crossesMidnight"]

    def validate(self, attrs):
        start = attrs.get("shift_start") or (self.instance.shift_start if self.instance else None)
        end = attrs.get("shift_end") or (self.instance.shift_end if self.instance else None)
        if start and end and start == end:
            raise serializers.ValidationError({"shiftEnd": "Shift start and end time cannot be equal."})
        return attrs

    def create(self, validated_data):
        employee = self.context["employee"]
        return WorkSchedule.objects.create(employee=employee, **validated_data)

    def update(self, instance, validated_data):
        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        instance.save()
        return instance


class EmployeeSerializer(serializers.ModelSerializer):
    """
    Matches the frontend's `EmployeeProfile` type field-for-field.

    `name`, `initials` and `email` come live from the linked user account and
    are read-only here; change them from the Users page. Everything else is
    the employee's HR data.
    """

    userId = serializers.PrimaryKeyRelatedField(source="user", read_only=True)
    name = serializers.CharField(read_only=True)
    initials = serializers.CharField(read_only=True)
    email = serializers.EmailField(read_only=True)

    joinedOn = serializers.SerializerMethodField()
    # Raw ISO date, additive alongside the "MMM YYYY" display string above —
    # needed by the frontend to compute real date ranges (e.g. "this
    # employee's attendance history should start at whichever is later:
    # their join date, or the start of the current month").
    joinedOnDate = serializers.DateField(source="joined_on", format="%Y-%m-%d", read_only=True)
    leavingOnDate = serializers.DateField(source="leaving_on", format="%Y-%m-%d", required=False, allow_null=True)

    basicSalary = serializers.SerializerMethodField()
    dailyRate = serializers.SerializerMethodField()
    payableBalance = serializers.SerializerMethodField()

    class Meta:
        model = Employee
        fields = [
            "id",
            "userId",
            "name",
            "initials",
            "department",
            "shift",
            "role",
            "joinedOn",
            "joinedOnDate",
            "leavingOnDate",
            "email",
            "phone",
            "is_active",
            "basicSalary",
            "dailyRate",
            "payableBalance",
        ]
        read_only_fields = ["id"]

    def get_basicSalary(self, obj):
        config = getattr(obj, "salary_config", None)
        return float(config.basic_salary) if config else None

    def get_dailyRate(self, obj):
        config = getattr(obj, "salary_config", None)
        if not config:
            return None
        dearness = config.dearness_allowance or 0
        return round(float(config.basic_salary + dearness) / 30, 2)

    def get_payableBalance(self, obj):
        config = getattr(obj, "salary_config", None)
        if not config:
            return None
        try:
            from attendance_system.payroll import ledger_services
            totals, err = ledger_services.compute_salary_ledger_totals(obj)
            return float(totals["total_payable"]) if totals and not err else None
        except Exception:
            return None

    def get_joinedOn(self, obj):
        # Frontend expects a pre-formatted "MMM YYYY" string (e.g. "Jan
        # 2024"), matching EmployeeProfile.joinedOn — we store a real
        # DateField and format it here rather than storing display text.
        return obj.joined_on.strftime("%b %Y") if obj.joined_on else None