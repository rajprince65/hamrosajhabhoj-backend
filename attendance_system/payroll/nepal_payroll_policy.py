# src/attendance_system/payroll/nepal_payroll_policy.py
"""
Nepal Labour Act 2074 (2017) statutory constants used by the salary
policy engine (payroll/services.py).

All numbers are sourced from:
  - Labour Act, 2074 (Sections 29, 34, 106)
  - Minimum Remuneration Fixation Committee gazette (2081 BS, effective
    from Shrawan 2081 / July 2024):
    Basic salary NPR 10,078 + Grade rate NPR 4,922 = NPR 15,000 total
  - Social Security Fund Act 2074 — SSF rates
  - Employees' Provident Fund Act 2019 — EPF/PF rates

Host projects can NOT override these through `settings.ATTENDANCE_SYSTEM`
because they reflect legal floors/rates set by statute, not business
configuration choices.  The only safe way to "override" them is to pin
a different version of this package if the gazette changes the figures.
"""


class OvertimeRules:
    """Labour Act 2074, Section 29."""

    # Maximum overtime that can be paid per calendar day (hours).
    # Employers may log more, but only this many hours attract the
    # overtime rate; the rest are flagged as `overtime_hours_over_cap`
    # in the salary breakdown.
    MAX_HOURS_PER_DAY: int = 4

    # Maximum payable overtime per week (hours) — same section.
    MAX_HOURS_PER_WEEK: int = 24

    # Statutory floor for the overtime multiplier: at minimum 1.5× the
    # normal hourly rate.  Employers may agree a higher rate; validated
    # in SalaryConfigSerializer.validate_overtimeMultiplier.
    MIN_MULTIPLIER: float = 1.5


class SSFRates:
    """
    Social Security Fund Act 2074 contribution rates.
    Applied to the employee's basic salary for the pay period.
    """

    # Employee's own contribution (deducted from gross).
    EMPLOYEE: float = 0.11  # 11 %

    # Employer's matching contribution (paid on top, not deducted from
    # the employee's net pay — shown in the breakdown for HR visibility).
    EMPLOYER: float = 0.20  # 20 %


class PFRates:
    """
    Employees' Provident Fund (EPF) rates under the EPF Act 2019.
    Applied to basic salary, same way as SSF above.
    """

    EMPLOYEE: float = 0.10  # 10 %
    EMPLOYER: float = 0.10  # 10 %


class NepalMinimumWage:
    """
    Minimum Remuneration Fixation Committee gazette, 2081 BS
    (effective Shrawan 2081 / July 2024).

    The statutory minimum is expressed as two components; `total()` is
    the figure the policy engine compares against `basic + dearness`.
    """

    # Minimum basic salary (NPR / month).
    BASIC: int = 12_450

    # Minimum grade rate / dearness allowance component (NPR / month).
    GRADE_RATE: int = 7_100

    @classmethod
    def total(cls) -> int:
        """Total statutory minimum remuneration (NPR / month) — 19,550."""
        return cls.BASIC + cls.GRADE_RATE  # 19,550


# Labour Act 2074, Section 34 — festival (Dashain) allowance.
# Minimum festival allowance is ONE month's basic salary per year.
# `services.check_festival_allowance_compliance` compares
# `config.festival_allowance_amount` against
# `config.basic_salary * FESTIVAL_ALLOWANCE_MONTHS_PER_YEAR`.
FESTIVAL_ALLOWANCE_MONTHS_PER_YEAR: int = 1
