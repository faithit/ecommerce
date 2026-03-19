import json
from decimal import Decimal

from django.contrib import messages
from django.db import transaction
from django.contrib.auth import login
from django.contrib.auth.decorators import login_required, user_passes_test
from django.http import JsonResponse
from django.db.models import Sum
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.csrf import csrf_exempt

from .forms import (
    CheckoutForm,
    CustomerLoginForm,
    CustomerProfileForm,
    CustomerRegistrationForm,
    ProductForm,
    UserProfileForm,
)
from .models import Order, OrderItem, Product
from .mpesa import MpesaError, stk_push

CART_SESSION_KEY = "cart"


def admin_required(view_func):
    return login_required(
        user_passes_test(lambda user: user.is_staff, login_url="login")(view_func),
        login_url="login",
    )


def _get_cart(request):
    return request.session.setdefault(CART_SESSION_KEY, {})


def _cart_summary(request):
    cart = request.session.get(CART_SESSION_KEY, {})
    product_ids = [int(product_id) for product_id in cart.keys()]
    products = Product.objects.filter(id__in=product_ids)

    items = []
    total_items = 0
    total_price = Decimal("0.00")

    for product in products:
        quantity = cart.get(str(product.id), 0)
        item_total = product.price * quantity
        items.append(
            {
                "product": product,
                "quantity": quantity,
                "item_total": item_total,
            }
        )
        total_items += quantity
        total_price += item_total

    return {
        "cart_items": items,
        "cart_count": total_items,
        "cart_total": total_price,
    }


def _clear_cart(request):
    request.session[CART_SESSION_KEY] = {}
    request.session.modified = True


def _create_order_from_cart(user, cart_data, cleaned_data):
    profile = user.customerprofile
    order = Order.objects.create(
        user=user,
        full_name=f"{user.first_name} {user.last_name}".strip() or user.username,
        email=user.email,
        phone_number=cleaned_data["phone_number"],
        delivery_address=cleaned_data["delivery_address"],
        total_amount=cart_data["cart_total"],
        status=Order.STATUS_PENDING,
    )

    for item in cart_data["cart_items"]:
        OrderItem.objects.create(
            order=order,
            product=item["product"],
            quantity=item["quantity"],
            unit_price=item["product"].price,
        )

    profile.phone_number = cleaned_data["phone_number"]
    profile.address = cleaned_data["delivery_address"]
    profile.save(update_fields=["phone_number", "address"])
    return order


def index(request):
    products = Product.objects.all()
    context = {
        "products": products,
        **_cart_summary(request),
    }
    return render(request, "store/index.html", context)


def customer_login(request):
    if request.user.is_authenticated:
        return redirect("dashboard" if request.user.is_staff else "profile")

    if request.method == "POST":
        form = CustomerLoginForm(request, data=request.POST)
        if form.is_valid():
            user = form.get_user()
            login(request, user)
            messages.success(request, f"Welcome back, {user.first_name or user.username}.")
            return redirect("dashboard" if user.is_staff else "profile")
    else:
        form = CustomerLoginForm(request)

    return render(
        request,
        "registration/login.html",
        {"form": form, **_cart_summary(request)},
    )


def register(request):
    if request.user.is_authenticated:
        return redirect("dashboard" if request.user.is_staff else "profile")

    if request.method == "POST":
        form = CustomerRegistrationForm(request.POST)
        if form.is_valid():
            user = form.save()
            login(request, user)
            messages.success(request, "Your FaithStore account has been created.")
            return redirect("profile")
    else:
        form = CustomerRegistrationForm()

    return render(
        request,
        "registration/register.html",
        {"form": form, **_cart_summary(request)},
    )


@login_required(login_url="login")
def profile(request):
    profile = request.user.customerprofile

    if request.method == "POST":
        user_form = UserProfileForm(request.POST, instance=request.user)
        profile_form = CustomerProfileForm(request.POST, request.FILES, instance=profile)
        if user_form.is_valid() and profile_form.is_valid():
            user_form.save()
            profile_form.save()
            messages.success(request, "Your profile has been updated.")
            return redirect("profile")
    else:
        user_form = UserProfileForm(instance=request.user)
        profile_form = CustomerProfileForm(instance=profile)

    context = {
        "user_form": user_form,
        "profile_form": profile_form,
        "profile_obj": profile,
        **_cart_summary(request),
    }
    return render(request, "store/profile.html", context)


@login_required(login_url="login")
def checkout(request):
    cart_data = _cart_summary(request)
    if not cart_data["cart_items"]:
        messages.error(request, "Your cart is empty. Add products before checkout.")
        return redirect("cart")

    initial = {
        "phone_number": request.user.customerprofile.phone_number,
        "delivery_address": request.user.customerprofile.address,
    }

    if request.method == "POST":
        form = CheckoutForm(request.POST)
        if form.is_valid():
            with transaction.atomic():
                for item in cart_data["cart_items"]:
                    item["product"].refresh_from_db()
                    if item["quantity"] > item["product"].stock:
                        messages.error(
                            request,
                            f"{item['product'].name} only has {item['product'].stock} item(s) available.",
                        )
                        return redirect("cart")

                order = _create_order_from_cart(request.user, cart_data, form.cleaned_data)

                try:
                    mpesa_response = stk_push(order)
                    order.mpesa_checkout_request_id = mpesa_response.get("CheckoutRequestID", "")
                    order.mpesa_merchant_request_id = mpesa_response.get("MerchantRequestID", "")
                    order.mpesa_response_description = mpesa_response.get("ResponseDescription", "")
                    order.status = Order.STATUS_AWAITING
                    order.save(
                        update_fields=[
                            "mpesa_checkout_request_id",
                            "mpesa_merchant_request_id",
                            "mpesa_response_description",
                            "status",
                            "updated_at",
                        ]
                    )
                except MpesaError as exc:
                    order.status = Order.STATUS_FAILED
                    order.mpesa_response_description = str(exc)
                    order.save(update_fields=["status", "mpesa_response_description", "updated_at"])
                    messages.error(request, str(exc))
                    return redirect("checkout")

            _clear_cart(request)
            messages.success(request, "M-Pesa prompt sent. Complete payment on your phone.")
            return redirect("order_detail", order_code=order.order_code)
    else:
        form = CheckoutForm(initial=initial)

    context = {
        "form": form,
        **cart_data,
    }
    return render(request, "store/checkout.html", context)


@login_required(login_url="login")
def order_detail(request, order_code):
    order = get_object_or_404(Order, order_code=order_code, user=request.user)
    context = {
        "order": order,
        **_cart_summary(request),
    }
    return render(request, "store/order_detail.html", context)


def cart_detail(request):
    context = _cart_summary(request)
    return render(request, "store/cart.html", context)


def add_to_cart(request, pk):
    product = get_object_or_404(Product, pk=pk)
    cart = _get_cart(request)
    product_id = str(product.id)
    current_quantity = cart.get(product_id, 0)
    if current_quantity < product.stock:
        cart[product_id] = current_quantity + 1
        request.session.modified = True
        messages.success(request, f"{product.name} added to your cart.")
    else:
        messages.error(request, f"Only {product.stock} item(s) available for {product.name}.")

    return redirect(request.POST.get("next") or "index")


def update_cart(request, pk):
    product = get_object_or_404(Product, pk=pk)
    cart = _get_cart(request)
    product_id = str(product.id)
    quantity = int(request.POST.get("quantity", 1))

    if quantity <= 0:
        cart.pop(product_id, None)
        messages.success(request, f"{product.name} removed from your cart.")
    else:
        cart[product_id] = min(quantity, product.stock)
        if quantity > product.stock:
            messages.error(request, f"Quantity adjusted to available stock for {product.name}.")
        else:
            messages.success(request, f"{product.name} quantity updated.")

    request.session.modified = True
    return redirect("cart")


def remove_from_cart(request, pk):
    product = get_object_or_404(Product, pk=pk)
    cart = _get_cart(request)
    cart.pop(str(product.id), None)
    request.session.modified = True
    messages.success(request, f"{product.name} removed from your cart.")
    return redirect("cart")


@csrf_exempt
def mpesa_callback(request):
    if request.method != "POST":
        return JsonResponse({"message": "Only POST allowed."}, status=405)

    payload = json.loads(request.body.decode("utf-8"))
    callback = payload.get("Body", {}).get("stkCallback", {})
    checkout_request_id = callback.get("CheckoutRequestID")
    result_code = callback.get("ResultCode")
    result_desc = callback.get("ResultDesc", "")

    if not checkout_request_id:
        return JsonResponse({"message": "Missing CheckoutRequestID."}, status=400)

    try:
        order = Order.objects.get(mpesa_checkout_request_id=checkout_request_id)
    except Order.DoesNotExist:
        return JsonResponse({"message": "Order not found."}, status=404)

    order.mpesa_response_description = result_desc

    if result_code == 0:
        metadata_items = callback.get("CallbackMetadata", {}).get("Item", [])
        metadata = {item.get("Name"): item.get("Value") for item in metadata_items if "Name" in item}
        if order.status != Order.STATUS_PAID:
            order.mpesa_receipt_number = metadata.get("MpesaReceiptNumber", "")
            order.status = Order.STATUS_PAID
            order.save(update_fields=["mpesa_receipt_number", "mpesa_response_description", "status", "updated_at"])

            for item in order.items.select_related("product"):
                product = item.product
                if product.stock >= item.quantity:
                    product.stock -= item.quantity
                    product.save(update_fields=["stock"])
    else:
        order.status = Order.STATUS_FAILED
        order.save(update_fields=["mpesa_response_description", "status", "updated_at"])

    return JsonResponse({"ResultCode": 0, "ResultDesc": "Accepted"})


@admin_required
def dashboard(request):
    products = Product.objects.all()
    total_products = products.count()
    total_stock = products.aggregate(total=Sum("stock"))["total"] or 0

    context = {
        "products": products,
        "total_products": total_products,
        "total_stock": total_stock,
        **_cart_summary(request),
    }
    return render(request, "store/dashboard.html", context)


@admin_required
def product_create(request):
    if request.method == "POST":
        form = ProductForm(request.POST, request.FILES)
        if form.is_valid():
            form.save()
            messages.success(request, "Product added successfully.")
            return redirect("dashboard")
    else:
        form = ProductForm()

    return render(
        request,
        "store/product_form.html",
        {"form": form, "page_title": "Add Product", "button_label": "Create Product"},
    )


@admin_required
def product_update(request, pk):
    product = get_object_or_404(Product, pk=pk)
    if request.method == "POST":
        form = ProductForm(request.POST, request.FILES, instance=product)
        if form.is_valid():
            form.save()
            messages.success(request, "Product updated successfully.")
            return redirect("dashboard")
    else:
        form = ProductForm(instance=product)

    return render(
        request,
        "store/product_form.html",
        {
            "form": form,
            "page_title": "Update Product",
            "button_label": "Save Changes",
            "product": product,
        },
    )


@admin_required
def product_delete(request, pk):
    product = get_object_or_404(Product, pk=pk)
    if request.method == "POST":
        product.delete()
        messages.success(request, "Product deleted successfully.")
        return redirect("dashboard")

    return render(request, "store/product_confirm_delete.html", {"product": product})
