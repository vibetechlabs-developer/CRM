import uuid
from django.db import models


class Client(models.Model):

    client_id = models.CharField(max_length=20, unique=True)

    first_name = models.CharField(max_length=100)
    last_name = models.CharField(max_length=100)

    email = models.EmailField()
    phone = models.CharField(max_length=15)
    phone_last10 = models.CharField(max_length=10, blank=True, default="", db_index=True, editable=False)

    occupation = models.CharField(max_length=120, blank=True)

    address = models.TextField(blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    last_interaction_date = models.DateTimeField(null=True, blank=True)

    # Synthetic Load Testing Run Isolation (Null for real/production records)
    synthetic_run = models.CharField(max_length=64, null=True, blank=True, db_index=True)

    def save(self, *args, **kwargs):
        from common.wa_phone import last_ten
        self.phone_last10 = last_ten(self.phone)
        if kwargs.get("update_fields") is not None and "phone" in kwargs["update_fields"]:
            kwargs["update_fields"] = set(kwargs["update_fields"]) | {"phone_last10"}
        if not self.client_id:
            self.client_id = f"CL-{uuid.uuid4().hex[:6].upper()}"
        super().save(*args, **kwargs)


    @property
    def full_name(self):
        return f"{self.first_name} {self.last_name}"

    def __str__(self):
        return self.full_name


class SyntheticRunRegistry(models.Model):
    """
    Dedicated registry for synthetic test runs.
    Enforces database-level collision-free allocation of run tags across all synthetic runs.
    """
    synth_run_id = models.CharField(max_length=64, unique=True)
    run_tag = models.CharField(max_length=8, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Synthetic Run Registry"
        verbose_name_plural = "Synthetic Run Registries"

    def __str__(self):
        return f"{self.synth_run_id} ({self.run_tag})"
