from django.contrib import admin

from .models import CustomerProfile, Order, OrderItem, Product


@admin.register(Product)
class ProductAdmin(admin.ModelAdmin):
    list_display = ("name", "price", "stock", "created_at", "updated_at")
    search_fields = ("name",)


@admin.register(CustomerProfile)
class CustomerProfileAdmin(admin.ModelAdmin):
    list_display = ("user", "phone_number")
    search_fields = ("user__username", "user__email", "phone_number")


class OrderItemInline(admin.TabularInline):
    model = OrderItem
    extra = 0
    readonly_fields = ("product", "quantity", "unit_price")


@admin.register(Order)
class OrderAdmin(admin.ModelAdmin):
    list_display = ("order_code", "user", "phone_number", "total_amount", "status", "created_at")
    list_filter = ("status", "created_at")
    search_fields = ("order_code", "user__username", "phone_number", "mpesa_receipt_number")
    inlines = [OrderItemInline]

# Register your models here.
