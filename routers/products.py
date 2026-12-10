# Product Catalog Endpoints for Affiliate Commerce

from fastapi import APIRouter, Depends, HTTPException, status, Query, UploadFile, File, Response
from sqlalchemy.orm import Session, joinedload
from sqlalchemy import case, func, or_
from typing import List, Optional
from decimal import Decimal
from urllib.parse import unquote
import re

from core.minio_service import (
    upload_digital_product,
    generate_download_url,
    delete_digital_product,
    upload_product_image,
    delete_product_image,
    sign_url,
    object_key_of,
)

ALLOWED_IMAGE_MIME_TYPES = {
    "image/jpeg",
    "image/jpg",
    "image/png",
    "image/webp",
    "image/gif",
}
MAX_IMAGE_FILE_SIZE = 10 * 1024 * 1024  # 10 MB

ALLOWED_DIGITAL_MIME_TYPES = {
    "application/pdf",
    "application/epub+zip",
    "application/zip",
    "application/x-zip-compressed",
    "video/mp4",
    "audio/mpeg",
    "audio/mp3",
}
MAX_DIGITAL_FILE_SIZE = 200 * 1024 * 1024  # 200 MB

from database.models import User
from database.affiliate_models import (
    BrandProfile,
    Product,
    ProductVariant,
    AffiliateLink,
    AffiliateClick,
    Order,
    AffiliateApproval
)
from schemas.affiliate import (
    ProductCreate,
    ProductUpdate,
    ProductResponse,
    ProductListItem,
    ProductVariantCreate,
    ProductVariantResponse,
    SuccessResponse,
    PaginatedResponse
)
from database.config import get_db
from auth.dependencies import get_current_user

router = APIRouter(prefix="/api/products", tags=["Products"])


def generate_uuid():
    import uuid
    return str(uuid.uuid4())


def generate_slug(name: str) -> str:
    """Generate URL-friendly slug from product name."""
    slug = name.lower()
    slug = re.sub(r'[^a-z0-9]+', '-', slug)
    slug = slug.strip('-')
    return slug


def ensure_unique_slug(db: Session, base_slug: str, product_id: Optional[str] = None) -> str:
    """Ensure slug is unique by appending counter if needed."""
    slug = base_slug
    counter = 1

    while True:
        query = db.query(Product).filter(Product.slug == slug)
        if product_id:
            query = query.filter(Product.id != product_id)

        if not query.first():
            return slug

        slug = f"{base_slug}-{counter}"
        counter += 1


@router.post("/", response_model=ProductResponse, status_code=status.HTTP_201_CREATED)
async def create_product(
    product_data: ProductCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Create a new product.
    Requires brand profile to be set up first.
    """
    # Get brand profile
    brand_profile = db.query(BrandProfile).filter(
        BrandProfile.user_id == current_user.id
    ).first()

    if not brand_profile:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Brand profile required. Create one first at /api/brand-profiles/"
        )

    # Generate slug
    base_slug = generate_slug(product_data.name)
    slug = ensure_unique_slug(db, base_slug)

    # Create product
    product_dict = product_data.dict(exclude={'variants'})
    new_product = Product(
        id=generate_uuid(),
        brand_profile_id=brand_profile.id,
        slug=slug,
        **product_dict
    )

    db.add(new_product)
    db.flush()  # Get product ID before adding variants

    # Create variants if provided
    if product_data.has_variants and product_data.variants:
        for variant_data in product_data.variants:
            variant = ProductVariant(
                id=generate_uuid(),
                product_id=new_product.id,
                **variant_data.dict()
            )
            db.add(variant)

    try:
        db.commit()
        db.refresh(new_product)
        return new_product
    except Exception as e:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Failed to create product: {str(e)}"
        )


@router.get("/", response_model=List[ProductListItem])
async def list_products(
    category: Optional[str] = None,
    status: Optional[str] = "active",
    search: Optional[str] = None,
    brand_profile_id: Optional[str] = None,
    min_commission: Optional[float] = None,
    max_commission: Optional[float] = None,
    is_digital: Optional[bool] = None,
    sort: str = Query("newest", pattern="^(newest|price_asc|price_desc)$"),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    response: Response = None,
    db: Session = Depends(get_db)
):
    """
    List all products (marketplace view).
    Public endpoint for influencers to browse products.
    Supports optional brand_profile_id filter for storefront views.
    The number of products matching the filters, across all pages, is sent
    in the X-Total-Count header.
    """
    query = db.query(Product).options(joinedload(Product.brand_profile))

    # Filters
    if status:
        query = query.filter(Product.status == status)

    if category:
        query = query.filter(Product.category == category)

    if brand_profile_id:
        query = query.filter(Product.brand_profile_id == brand_profile_id)

    if is_digital is not None:
        query = query.filter(Product.is_digital.is_(is_digital))

    if search:
        search_term = f"%{search}%"
        query = query.filter(
            or_(
                Product.name.ilike(search_term),
                Product.description.ilike(search_term)
            )
        )

    if min_commission is not None:
        query = query.filter(
            or_(
                Product.commission_rate >= min_commission,
                Product.fixed_commission >= min_commission
            )
        )

    # Pagination
    total = query.count()
    if response is not None:
        response.headers["X-Total-Count"] = str(total)
    if sort == "newest":
        order = [Product.created_at.desc(), Product.id]
    else:
        # Priced items first; "price on request" items always last.
        unpriced = case((or_(Product.call_to_order.is_(True), Product.price.is_(None)), 1), else_=0)
        order = [unpriced, Product.price.asc() if sort == "price_asc" else Product.price.desc(), Product.created_at.desc(), Product.id]
    products = query.order_by(*order).offset((page - 1) * page_size).limit(page_size).all()

    # Enrich with brand name and signed URLs
    results = []
    for p in products:
        brand_name = None
        if p.brand_profile and p.brand_profile.brand:
            brand_name = p.brand_profile.brand.name
        
        # Sign URLs
        thumbnail = sign_url(p.thumbnail) if p.thumbnail else None
        
        results.append(ProductListItem(
            id=p.id,
            name=p.name,
            slug=p.slug,
            category=p.category,
            call_to_order=bool(p.call_to_order),
            price=p.price,
            compare_at_price=p.compare_at_price,
            currency=p.currency,
            commission_type=p.commission_type,
            commission_rate=p.commission_rate,
            fixed_commission=p.fixed_commission,
            thumbnail=thumbnail,
            in_stock=p.in_stock,
            status=p.status,
            is_digital=p.is_digital,
            has_digital_file=bool(p.digital_file_key),
            total_clicks=p.total_clicks or 0,
            total_orders=p.total_orders or 0,
            active_affiliates_count=p.active_affiliates_count or 0,
            pending_approvals_count=0,
            brand_profile_id=p.brand_profile_id,
            brand_name=brand_name,
            brand_whatsapp_number=p.brand_profile.whatsapp_number if p.brand_profile else None,
            description=p.description,
        ))

    return results


@router.get("/my-products", response_model=List[ProductListItem])
async def list_my_products(
    status: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """Get all products belonging to current brand (or all for admins) with stats."""
    # Check if user is admin
    role_val = current_user.role.value if hasattr(current_user.role, 'value') else str(current_user.role)
    is_admin = role_val.lower() == "admin"

    if is_admin:
        query = db.query(Product)
    else:
        brand_profile = db.query(BrandProfile).filter(
            BrandProfile.user_id == current_user.id
        ).first()

        if not brand_profile:
            return []

        query = db.query(Product).filter(
            Product.brand_profile_id == brand_profile.id
        )

    if status:
        query = query.filter(Product.status == status)

    products = query.all()

    # Build response with stats
    result = []
    for product in products:
        # Count clicks
        clicks_count = db.query(func.count(AffiliateClick.id)).filter(
            AffiliateClick.product_id == product.id
        ).scalar() or 0

        # Count orders
        orders_count = db.query(func.count(Order.id)).filter(
            Order.product_id == product.id
        ).scalar() or 0

        # Count active affiliates (all generated affiliate links are active)
        affiliates_count = db.query(func.count(AffiliateLink.id.distinct())).filter(
            AffiliateLink.product_id == product.id
        ).scalar() or 0

        # Count pending approval requests
        pending_approvals = db.query(func.count(AffiliateApproval.id)).filter(
            AffiliateApproval.product_id == product.id,
            AffiliateApproval.status == "pending"
        ).scalar() or 0

        # Create response item with signed thumbnail
        product_dict = {
            "id": product.id,
            "name": product.name,
            "slug": product.slug,
            "category": product.category,
            "call_to_order": bool(product.call_to_order),
            "price": product.price,
            "compare_at_price": product.compare_at_price,
            "currency": product.currency,
            "commission_type": product.commission_type,
            "commission_rate": product.commission_rate,
            "fixed_commission": product.fixed_commission,
            "thumbnail": sign_url(product.thumbnail) if product.thumbnail else None,
            "in_stock": product.in_stock,
            "status": product.status,
            "is_digital": product.is_digital,
            "has_digital_file": bool(product.digital_file_key),
            "total_clicks": clicks_count,
            "total_orders": orders_count,
            "active_affiliates_count": affiliates_count,
            "pending_approvals_count": pending_approvals
        }
        result.append(ProductListItem(**product_dict))

    return result


# ============================================================================
# ADMIN ENDPOINTS (must be before /{product_id} to avoid path conflicts)
# ============================================================================

@router.get("/admin/all-products")
async def admin_get_all_products(
    status_filter: Optional[str] = None,
    search: Optional[str] = None,
    page: int = Query(1, ge=1),
    limit: int = Query(50, ge=1, le=100),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """Admin: Get all products across the system."""
    role_val = current_user.role.value if hasattr(current_user.role, 'value') else str(current_user.role)
    if role_val.lower() != "admin":
        raise HTTPException(status_code=403, detail="Admin access required")

    query = db.query(Product).options(
        joinedload(Product.brand_profile)
    ).order_by(Product.created_at.desc())

    if status_filter and status_filter != "all":
        query = query.filter(Product.status == status_filter)

    if search:
        query = query.filter(or_(
            Product.name.ilike(f"%{search}%"),
            Product.category.ilike(f"%{search}%"),
        ))

    total = query.count()
    products = query.offset((page - 1) * limit).limit(limit).all()

    return {
        "products": [
            {
                "id": p.id,
                "name": p.name,
                "slug": p.slug,
                "category": p.category,
                "call_to_order": bool(p.call_to_order),
                "price": float(p.price) if p.price is not None else None,
                "currency": p.currency,
                "status": p.status,
                "is_digital": p.is_digital,
                "has_digital_file": bool(p.digital_file_key),
                "digital_file_name": p.digital_file_name,
                "digital_file_type": p.digital_file_type,
                "thumbnail": sign_url(p.thumbnail) if p.thumbnail else None,
                "in_stock": p.in_stock,
                "total_orders": p.total_orders,
                "total_sales_amount": float(p.total_sales_amount or 0),
                "commission_type": p.commission_type,
                "commission_rate": float(p.commission_rate or 0),
                "brand_name": (p.brand_profile.brand.name if p.brand_profile and p.brand_profile.brand else "N/A"),
                "created_at": p.created_at.isoformat() if p.created_at else None,
            }
            for p in products
        ],
        "total": total,
        "page": page,
        "limit": limit,
        "pages": (total + limit - 1) // limit
    }


@router.get("/{product_id}", response_model=ProductResponse)
async def get_product(
    product_id: str,
    db: Session = Depends(get_db)
):
    """Get product details by ID."""
    product = db.query(Product).filter(
        Product.id == product_id
    ).options(joinedload(Product.variants)).first()

    if not product:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Product not found"
        )

    return ProductResponse.from_orm(product)


@router.get("/slug/{slug}", response_model=ProductResponse)
async def get_product_by_slug(
    slug: str,
    db: Session = Depends(get_db)
):
    """Get product details by slug (for customer view)."""
    product = db.query(Product).filter(
        Product.slug == slug
    ).options(joinedload(Product.variants)).first()

    if not product:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Product not found"
        )

    return ProductResponse.from_orm(product)


@router.put("/{product_id}", response_model=ProductResponse)
async def update_product(
    product_id: str,
    product_data: ProductUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """Update product. Only brand owner can update."""
    # Get brand profile
    brand_profile = db.query(BrandProfile).filter(
        BrandProfile.user_id == current_user.id
    ).first()

    if not brand_profile:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Not authorized"
        )

    # Get product
    product = db.query(Product).filter(
        Product.id == product_id,
        Product.brand_profile_id == brand_profile.id
    ).first()

    if not product:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Product not found or you don't have permission"
        )

    # Update fields
    update_data = product_data.dict(exclude_unset=True)
    if update_data.get("call_to_order"):
        update_data["price"] = None
        update_data["compare_at_price"] = None

    # The link only moves when the title really changes: the edit screen sends the title on every save, and a link that
    # has been shared must survive an ordinary edit.
    new_name = update_data.pop('name', None)
    if new_name and new_name != product.name:
        product.name = new_name
        product.slug = ensure_unique_slug(db, generate_slug(new_name), product_id)

    for field, value in update_data.items():
        setattr(product, field, value)

    try:
        db.commit()
        db.refresh(product)
        return product
    except Exception as e:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Failed to update product: {str(e)}"
        )


@router.delete("/{product_id}", response_model=SuccessResponse)
async def delete_product(
    product_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Delete product (soft delete - archives it).
    Only brand owner can delete.
    """
    brand_profile = db.query(BrandProfile).filter(
        BrandProfile.user_id == current_user.id
    ).first()

    if not brand_profile:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Not authorized"
        )

    product = db.query(Product).filter(
        Product.id == product_id,
        Product.brand_profile_id == brand_profile.id
    ).first()

    if not product:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Product not found"
        )

    # Soft delete - archive instead of deleting
    product.status = "archived"
    db.commit()

    return SuccessResponse(
        success=True,
        message="Product archived successfully"
    )


@router.get("/categories/list", response_model=List[str])
async def list_categories(db: Session = Depends(get_db)):
    """Get list of all product categories (only from active products)."""
    categories = db.query(Product.category).filter(
        Product.status == "active",
        Product.category.isnot(None),
        Product.category != ""
    ).distinct().all()
    return sorted([cat[0] for cat in categories if cat[0]])


@router.get("/storefront/{brand_profile_id}")
async def get_storefront(
    brand_profile_id: str,
    category: Optional[str] = None,
    search: Optional[str] = None,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db)
):
    """
    Public storefront: brand profile info + its active products.
    """
    from database.models import Brand

    profile = db.query(BrandProfile).filter(
        BrandProfile.id == brand_profile_id,
        BrandProfile.is_active == True
    ).first()

    if not profile:
        raise HTTPException(status_code=404, detail="Storefront not found")

    brand_name = profile.brand.name if profile.brand else None

    # Products query
    query = db.query(Product).filter(
        Product.brand_profile_id == brand_profile_id,
        Product.status == "active"
    )

    if category:
        query = query.filter(Product.category == category)

    if search:
        search_term = f"%{search}%"
        query = query.filter(
            or_(Product.name.ilike(search_term), Product.description.ilike(search_term))
        )

    total = query.count()
    products = query.order_by(Product.created_at.desc()).offset((page - 1) * page_size).limit(page_size).all()

    # Get categories for this brand's products
    brand_categories = db.query(Product.category).filter(
        Product.brand_profile_id == brand_profile_id,
        Product.status == "active",
        Product.category.isnot(None),
        Product.category != ""
    ).distinct().all()

    return {
        "brand_profile": {
            "id": profile.id,
            "brand_id": profile.brand_id,
            "brand_name": brand_name,
            "business_description": profile.business_description,
            "business_category": profile.business_category,
            "business_location": profile.business_location,
            "business_hours": profile.business_hours,
            "website_url": profile.website_url,
            "instagram_handle": profile.instagram_handle,
            "facebook_page": profile.facebook_page,
            "whatsapp_number": profile.whatsapp_number,
        },
        "categories": sorted([c[0] for c in brand_categories if c[0]]),
        "products": [
            {
                "id": p.id,
                "name": p.name,
                "slug": p.slug,
                "category": p.category,
                "call_to_order": bool(p.call_to_order),
                "price": float(p.price) if p.price is not None else None,
                "compare_at_price": float(p.compare_at_price) if p.compare_at_price else None,
                "currency": p.currency,
                "thumbnail": sign_url(p.thumbnail) if p.thumbnail else None,
                "in_stock": p.in_stock,
                "is_digital": p.is_digital,
                "description": p.description,
                "status": p.status,
            }
            for p in products
        ],
        "total": total,
        "page": page,
        "page_size": page_size,
        "pages": (total + page_size - 1) // page_size,
    }


@router.post("/{product_id}/variants", response_model=ProductVariantResponse, status_code=status.HTTP_201_CREATED)
async def add_product_variant(
    product_id: str,
    variant_data: ProductVariantCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """Add a variant to a product."""
    # Verify ownership
    brand_profile = db.query(BrandProfile).filter(
        BrandProfile.user_id == current_user.id
    ).first()

    product = db.query(Product).filter(
        Product.id == product_id,
        Product.brand_profile_id == brand_profile.id
    ).first()

    if not product:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Product not found or not authorized"
        )

    # Create variant
    variant = ProductVariant(
        id=generate_uuid(),
        product_id=product_id,
        **variant_data.dict()
    )

    product.has_variants = True

    try:
        db.add(variant)
        db.commit()
        db.refresh(variant)
        return variant
    except Exception as e:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Failed to add variant: {str(e)}"
        )


@router.get("/{product_id}/affiliates-count", response_model=dict)
async def get_product_affiliates_count(
    product_id: str,
    db: Session = Depends(get_db)
):
    """Get count of active affiliates promoting this product."""
    count = db.query(AffiliateLink).filter(
        AffiliateLink.product_id == product_id
    ).count()

    return {"product_id": product_id, "affiliates_count": count}


# ============================================================================
# DIGITAL PRODUCT FILE MANAGEMENT
# ============================================================================

@router.post("/{product_id}/upload-file", response_model=dict, status_code=status.HTTP_200_OK)
async def upload_digital_file(
    product_id: str,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Upload the digital file (PDF, EPUB, ZIP, MP4, MP3) for a product.
    Only the brand owner can upload.  File is stored in MinIO.
    Returns updated file metadata.
    """
    # Verify ownership
    brand_profile = db.query(BrandProfile).filter(
        BrandProfile.user_id == current_user.id
    ).first()
    if not brand_profile:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Not authorized")

    product = db.query(Product).filter(
        Product.id == product_id,
        Product.brand_profile_id == brand_profile.id
    ).first()
    if not product:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Product not found")

    # Validate MIME type
    content_type = file.content_type or "application/octet-stream"
    if content_type not in ALLOWED_DIGITAL_MIME_TYPES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"File type '{content_type}' not allowed. Supported: PDF, EPUB, ZIP, MP4, MP3."
        )

    # Read file bytes & validate size
    file_bytes = await file.read()
    if len(file_bytes) > MAX_DIGITAL_FILE_SIZE:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail="File exceeds maximum size of 200 MB."
        )

    # Delete previous file if one existed
    if product.digital_file_key:
        delete_digital_product(product.digital_file_key)

    # Upload to MinIO
    result = upload_digital_product(
        file_bytes=file_bytes,
        original_filename=file.filename or "download",
        content_type=content_type,
        product_id=product_id,
    )

    # Persist metadata to DB
    product.is_digital = True
    product.digital_file_key = result["object_key"]
    product.digital_file_name = result["file_name"]
    product.digital_file_size = result["file_size"]
    product.digital_file_type = result["content_type"]
    product.requires_shipping = False  # digital = no shipping

    db.commit()
    db.refresh(product)

    return {
        "success": True,
        "message": "Digital file uploaded successfully.",
        "file_name": product.digital_file_name,
        "file_size": product.digital_file_size,
        "file_type": product.digital_file_type,
    }


@router.get("/{product_id}/download-file", status_code=status.HTTP_200_OK)
async def get_digital_file_download_url(
    product_id: str,
    order_id: Optional[str] = Query(None, description="Order ID to verify purchase"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Generate a presigned download URL for a purchased digital product.
    - Brand owners can download their own products directly.
    - Buyers must supply a valid order_id that belongs to them and is not cancelled.
    URL expires in 24 hours.
    """
    from database.affiliate_models import Order

    product = db.query(Product).filter(Product.id == product_id).first()
    if not product:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Product not found")

    if not product.is_digital or not product.digital_file_key:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="No digital file for this product")

    # Check if requester is admin — admins can download any product
    role_val = current_user.role.value if hasattr(current_user.role, 'value') else str(current_user.role)
    is_admin = role_val.lower() == "admin"

    if not is_admin:
        # Check if requester is the brand owner
        brand_profile = db.query(BrandProfile).filter(
            BrandProfile.user_id == current_user.id,
            BrandProfile.id == product.brand_profile_id
        ).first()

        if not brand_profile:
            # Must be a verified buyer
            if not order_id:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Provide your order_id to download this product."
                )
            order = db.query(Order).filter(
                Order.id == order_id,
                Order.product_id == product_id,
                Order.customer_email == current_user.email,
            ).first()
            if not order:
                raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="No valid purchase found for this product")
            if order.status == "cancelled":
                raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Order has been cancelled")

            # Increment download counter
            order.digital_download_count = (order.digital_download_count or 0) + 1
            db.commit()

    # Generate presigned URL (24 h expiry)
    url = generate_download_url(product.digital_file_key)
    return {
        "download_url": url,
        "file_name": product.digital_file_name,
        "file_type": product.digital_file_type,
        "expires_in_seconds": 86400,
    }


@router.delete("/{product_id}/delete-file", response_model=dict)
async def delete_digital_file(
    product_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Remove the digital file from a product (brand owner only)."""
    brand_profile = db.query(BrandProfile).filter(
        BrandProfile.user_id == current_user.id
    ).first()
    if not brand_profile:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Not authorized")

    product = db.query(Product).filter(
        Product.id == product_id,
        Product.brand_profile_id == brand_profile.id
    ).first()
    if not product:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Product not found")

    if product.digital_file_key:
        delete_digital_product(product.digital_file_key)

    product.digital_file_key = None
    product.digital_file_name = None
    product.digital_file_size = None
    product.digital_file_type = None
    db.commit()

    return {"success": True, "message": "Digital file deleted."}


# ============================================================================
# PRODUCT IMAGE MANAGEMENT
# ============================================================================

@router.post("/{product_id}/upload-image", response_model=dict, status_code=status.HTTP_200_OK)
async def upload_product_image_endpoint(
    product_id: str,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Upload a product image (JPEG, PNG, WebP, GIF) for a product.
    Only the brand owner can upload.  File is stored in MinIO.
    Returns the presigned URL (7-day) and object key.
    Up to 10 images per product are supported.
    """
    # Verify ownership
    brand_profile = db.query(BrandProfile).filter(
        BrandProfile.user_id == current_user.id
    ).first()
    if not brand_profile:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Not authorized")

    product = db.query(Product).filter(
        Product.id == product_id,
        Product.brand_profile_id == brand_profile.id
    ).first()
    if not product:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Product not found")

    # Validate MIME type
    content_type = file.content_type or "application/octet-stream"
    if content_type not in ALLOWED_IMAGE_MIME_TYPES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"File type '{content_type}' not allowed. Supported: JPEG, PNG, WebP, GIF."
        )

    # Read file bytes & validate size
    file_bytes = await file.read()
    if len(file_bytes) > MAX_IMAGE_FILE_SIZE:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail="Image exceeds maximum size of 10 MB."
        )

    # Upload to MinIO (returns object_key, url, file_name, file_size, content_type)
    result = upload_product_image(
        file_bytes=file_bytes,
        original_filename=file.filename or "image.jpg",
        content_type=content_type,
        product_id=product_id,
    )

    # Append to product.images list and keep thumbnail as first image
    # We store the OBJECT KEY instead of the URL to prevent expiry issues.
    existing_images = list(product.images or [])
    existing_images.append(result["object_key"])
    product.images = existing_images
    if not product.thumbnail:
        product.thumbnail = result["object_key"]

    db.commit()
    db.refresh(product)

    # For the response, we return freshly signed URLs
    return {
        "success": True,
        "object_key": result["object_key"],
        "url": sign_url(result["object_key"]),
        "file_name": result["file_name"],
        "file_size": result["file_size"],
        "content_type": result["content_type"],
        "images": [sign_url(img) for img in product.images],
        "thumbnail": sign_url(product.thumbnail),
    }


@router.delete("/{product_id}/delete-image", response_model=dict)
async def delete_product_image_endpoint(
    product_id: str,
    object_key: str = Query(..., description="MinIO object key to delete"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Delete a specific product image by its MinIO object key.
    Removes the image from MinIO and from the product's images list.
    Brand owner only.
    """
    brand_profile = db.query(BrandProfile).filter(
        BrandProfile.user_id == current_user.id
    ).first()
    if not brand_profile:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Not authorized")

    product = db.query(Product).filter(
        Product.id == product_id,
        Product.brand_profile_id == brand_profile.id
    ).first()
    if not product:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Product not found")

    # The screen takes the key out of the address it was shown, so it may arrive percent-encoded. Only a file this
    # product actually has can be removed.
    wanted = {object_key, unquote(object_key)}
    existing_images = list(product.images or [])
    found = [img for img in existing_images + [product.thumbnail] if img and object_key_of(img) in wanted]
    if not found:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="That image is not on this product")

    delete_product_image(object_key_of(found[0]))
    updated_images = [img for img in existing_images if object_key_of(img) not in wanted]
    product.images = updated_images

    # Reset thumbnail if it was deleted
    if product.thumbnail and object_key_of(product.thumbnail) in wanted:
        product.thumbnail = updated_images[0] if updated_images else None

    db.commit()

    return {
        "success": True,
        "message": "Image deleted.",
        "images": product.images,
        "thumbnail": product.thumbnail,
    }

