# Affiliate System Endpoints (for Influencers)

from fastapi import APIRouter, Depends, HTTPException, status, Request
from sqlalchemy.orm import Session
from sqlalchemy import func
from typing import List, Optional
from datetime import datetime
import re

from database.models import User
from database.marketplace_models import InfluencerProfile
from database.affiliate_models import (
    Product,
    AffiliateApproval,
    AffiliateLink,
    AffiliateClick,
    BrandProfile
)
from schemas.affiliate import (
    AffiliateApprovalCreate,
    AffiliateApprovalResponse,
    AffiliateApprovalReview,
    AffiliateLinkResponse,
    SuccessResponse,
    InfluencerBasicInfo
)

from database.config import get_db
from auth.staff import can
from auth.dependencies import get_current_user
from core.minio_service import sign_url

router = APIRouter(prefix="/api/affiliate", tags=["Affiliate System"])


def generate_uuid():
    import uuid
    return str(uuid.uuid4())


def generate_affiliate_code(influencer_id: str, db: Session) -> str:
    """Generate unique affiliate code for influencer."""
    # Get influencer profile
    profile = db.query(InfluencerProfile).filter(
        InfluencerProfile.id == influencer_id
    ).first()

    if not profile:
        raise ValueError("Influencer profile not found")

    # Try to use Instagram handle or display name
    base_name = profile.instagram_handle or profile.display_name
    # Clean it up
    cleaned = re.sub(r'[^A-Za-z0-9]', '', base_name).upper()[:10]

    # Add year
    year = datetime.now().year
    code = f"{cleaned}{year}"

    # Ensure uniqueness
    counter = 1
    original_code = code
    while db.query(AffiliateLink).filter(AffiliateLink.affiliate_code == code).first():
        code = f"{original_code}_{counter}"
        counter += 1

    return code


# ============================================================================
# AFFILIATE APPLICATIONS (Influencers applying to promote products)
# ============================================================================

@router.post("/apply", response_model=AffiliateApprovalResponse, status_code=status.HTTP_201_CREATED)
async def apply_to_promote_product(
    application: AffiliateApprovalCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Influencer applies to promote a product.
    May be auto-approved based on product settings.
    """
    # Get influencer profile
    influencer = db.query(InfluencerProfile).filter(
        InfluencerProfile.user_id == current_user.id
    ).first()

    if not influencer:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Influencer profile required. Complete your profile first."
        )

    # Get product
    product = db.query(Product).filter(
        Product.id == application.product_id,
        Product.status == "active"
    ).first()

    if not product:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Product not found or not available"
        )

    # Check if already applied
    existing = db.query(AffiliateApproval).filter(
        AffiliateApproval.influencer_id == influencer.id,
        AffiliateApproval.product_id == application.product_id
    ).first()

    if existing:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Already applied. Status: {existing.status}"
        )

    # Determine if auto-approve
    approval_status = "pending"

    if product.auto_approve:
        # Check criteria
        criteria = product.approval_criteria or {}
        meets_criteria = True

        if criteria.get('min_followers'):
            total_followers = (
                (influencer.instagram_followers or 0) +
                (influencer.tiktok_followers or 0) +
                (influencer.youtube_subscribers or 0)
            )
            if total_followers < criteria['min_followers']:
                meets_criteria = False

        if criteria.get('min_engagement_rate'):
            avg_engagement = (
                (influencer.instagram_engagement_rate or 0) +
                (influencer.tiktok_engagement_rate or 0)
            ) / 2
            if avg_engagement < criteria['min_engagement_rate']:
                meets_criteria = False

        if criteria.get('min_rating'):
            if (influencer.rating or 0) < criteria['min_rating']:
                meets_criteria = False

        if meets_criteria:
            approval_status = "approved"

    # Create application
    new_approval = AffiliateApproval(
        id=generate_uuid(),
        influencer_id=influencer.id,
        product_id=application.product_id,
        status=approval_status,
        application_message=application.application_message,
        application_data=application.application_data,
        approved_at=datetime.utcnow() if approval_status == "approved" else None
    )

    db.add(new_approval)

    # If auto-approved, generate affiliate link immediately
    if approval_status == "approved":
        try:
            affiliate_code = generate_affiliate_code(influencer.id, db)
            link_url = f"https://dexter.vitaldigitalmedia.net/shop/p/{product.slug}?ref={affiliate_code}"

            affiliate_link = AffiliateLink(
                id=generate_uuid(),
                influencer_id=influencer.id,
                product_id=product.id,
                affiliate_code=affiliate_code,
                link_url=link_url
            )
            db.add(affiliate_link)

            # Update product affiliates count
            product.active_affiliates_count = (product.active_affiliates_count or 0) + 1

        except Exception as e:
            db.rollback()
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=f"Failed to generate affiliate link: {str(e)}"
            )

    try:
        db.commit()
        db.refresh(new_approval)
        return new_approval
    except Exception as e:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Failed to submit application: {str(e)}"
        )


@router.get("/applications", response_model=List[AffiliateApprovalResponse])
async def get_my_applications(
    status: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """Get all applications submitted by current influencer."""
    influencer = db.query(InfluencerProfile).filter(
        InfluencerProfile.user_id == current_user.id
    ).first()

    if not influencer:
        return []

    query = db.query(AffiliateApproval).filter(
        AffiliateApproval.influencer_id == influencer.id
    )

    if status:
        query = query.filter(AffiliateApproval.status == status)

    return query.order_by(AffiliateApproval.created_at.desc()).all()


@router.put("/applications/{approval_id}/review", response_model=AffiliateApprovalResponse)
async def review_affiliate_application(
    approval_id: str,
    review: AffiliateApprovalReview,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Brand reviews and approves/rejects affiliate application.
    Only brand that owns the product can review.
    """
    # Check if user is admin
    role_val = current_user.role.value if hasattr(current_user.role, 'value') else str(current_user.role)
    is_admin = can(current_user, "marketplace")

    if not is_admin:
        # Get brand profile
        brand_profile = db.query(BrandProfile).filter(
            BrandProfile.user_id == current_user.id
        ).first()

        if not brand_profile:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Not authorized. Brand profile required."
            )

    # Get application
    approval = db.query(AffiliateApproval).filter(
        AffiliateApproval.id == approval_id
    ).first()

    if not approval:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Application not found"
        )

    # Verify brand owns the product (skip for admin)
    product = db.query(Product).filter(
        Product.id == approval.product_id
    ).first()

    if not product:
        raise HTTPException(status_code=404, detail="Product not found")

    if not is_admin and product.brand_profile_id != brand_profile.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Not authorized to review this application"
        )

    # Update approval
    approval.status = review.status
    approval.reviewed_at = datetime.utcnow()
    approval.reviewed_by = current_user.id
    approval.rejection_reason = review.rejection_reason

    if review.status == "approved":
        approval.approved_at = datetime.utcnow()

        # Generate affiliate link
        try:
            affiliate_code = generate_affiliate_code(approval.influencer_id, db)
            link_url = f"https://dexter.vitaldigitalmedia.net/shop/p/{product.slug}?ref={affiliate_code}"

            affiliate_link = AffiliateLink(
                id=generate_uuid(),
                influencer_id=approval.influencer_id,
                product_id=product.id,
                affiliate_code=affiliate_code,
                link_url=link_url
            )
            db.add(affiliate_link)

            # Update product affiliates count
            product.active_affiliates_count = (product.active_affiliates_count or 0) + 1

        except Exception as e:
            db.rollback()
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=f"Failed to generate affiliate link: {str(e)}"
            )

    try:
        db.commit()
        db.refresh(approval)
        return approval
    except Exception as e:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Failed to review application: {str(e)}"
        )


# ============================================================================
# AFFILIATE LINKS
# ============================================================================

@router.get("/links")
async def get_my_affiliate_links(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """Get all affiliate links for current influencer, enriched with product details."""
    influencer = db.query(InfluencerProfile).filter(
        InfluencerProfile.user_id == current_user.id
    ).first()

    if not influencer:
        return []

    links = db.query(AffiliateLink).filter(
        AffiliateLink.influencer_id == influencer.id
    ).order_by(AffiliateLink.generated_at.desc()).all()

    result = []
    for link in links:
        product = link.product  # via relationship
        result.append({
            "id": link.id,
            "influencer_id": link.influencer_id,
            "product_id": link.product_id,
            "affiliate_code": link.affiliate_code,
            "link_url": link.link_url,
            "short_url": link.short_url,
            "qr_code_url": link.qr_code_url,
            "clicks": link.clicks,
            "orders": link.orders,
            "total_sales_amount": float(link.total_sales_amount or 0),
            "total_commission_earned": float(link.total_commission_earned or 0),
            "generated_at": link.generated_at.isoformat() if link.generated_at else None,
            "last_clicked_at": link.last_clicked_at.isoformat() if link.last_clicked_at else None,
            # Product details for frontend display
            "product": {
                "name": product.name if product else "Unknown Product",
                "slug": product.slug if product else None,
                "thumbnail": sign_url(product.thumbnail) if product and product.thumbnail else None,
                "category": product.category if product else None,
                "price": float(product.price) if product.price is not None else None,
                "call_to_order": bool(product.call_to_order),
                "commission_type": product.commission_type if product else None,
                "commission_rate": float(product.commission_rate) if product and product.commission_rate else None,
                "fixed_commission": float(product.fixed_commission) if product and product.fixed_commission else None,
            } if product else None
        })

    return result


@router.get("/links/{product_id}", response_model=AffiliateLinkResponse)
async def get_affiliate_link_for_product(
    product_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """Get affiliate link for a specific product."""
    influencer = db.query(InfluencerProfile).filter(
        InfluencerProfile.user_id == current_user.id
    ).first()

    if not influencer:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Influencer profile required"
        )

    link = db.query(AffiliateLink).filter(
        AffiliateLink.influencer_id == influencer.id,
        AffiliateLink.product_id == product_id
    ).first()

    if not link:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Affiliate link not found. Apply to promote this product first."
        )

    return link


@router.get("/brand/influencers", response_model=List[InfluencerBasicInfo])
async def get_brand_influencers(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Get all approved influencers for this brand.
    An influencer is considered a 'brand influencer' if they have 
    at least one approved affiliate application for the brand's products.
    """
    # Verify brand profile
    brand_profile = db.query(BrandProfile).filter(
        BrandProfile.user_id == current_user.id
    ).first()
    
    if not brand_profile:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Brand profile required"
        )
        
    # Get influencers with approved applications for this brand's products
    influencers = db.query(InfluencerProfile).join(
        AffiliateApproval, InfluencerProfile.id == AffiliateApproval.influencer_id
    ).join(
        Product, AffiliateApproval.product_id == Product.id
    ).filter(
        Product.brand_profile_id == brand_profile.id,
        AffiliateApproval.status == "approved"
    ).distinct().all()
    
    # Sign URLs for profile pictures if they exist (though InfluencerProfile might not have them in this table)
    # InfluencerProfile in database/marketplace_models.py
    
    return influencers


@router.get("/storefront/{influencer_id}")
async def get_influencer_storefront(
    influencer_id: str,
    db: Session = Depends(get_db)
):
    """
    Public endpoint to get an influencer's curated storefront.
    Returns influencer profile and all active products they are promoting.
    """
    influencer = db.query(InfluencerProfile).filter(
        InfluencerProfile.id == influencer_id
    ).first()

    # Robustness: Try user_id if id lookup fails
    if not influencer:
        influencer = db.query(InfluencerProfile).filter(
            InfluencerProfile.user_id == influencer_id
        ).first()

    if not influencer:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Influencer not found"
        )
        
    user = db.query(User).filter(User.id == influencer.user_id).first()

    links = db.query(AffiliateLink).filter(
        AffiliateLink.influencer_id == influencer_id
    ).all()

    products_data = []
    for link in links:
        product = db.query(Product).filter(
            Product.id == link.product_id,
            Product.status == "active"
        ).first()
        
        if product:
            products_data.append({
                "product_id": product.id,
                "name": product.name,
                "slug": product.slug,
                "thumbnail": sign_url(product.thumbnail) if product.thumbnail else None,
                "category": product.category,
                "price": float(product.price) if product.price is not None else None,
                "call_to_order": bool(product.call_to_order),
                "brand_whatsapp_number": product.brand_profile.whatsapp_number if product.brand_profile else None,
                "currency": product.currency,
                "is_digital": product.is_digital,
                "brand_profile_id": product.brand_profile_id,
                "brand_name": product.brand_profile.brand.name if product.brand_profile and product.brand_profile.brand else None,
                "affiliate_code": link.affiliate_code,
                "link_url": link.link_url
            })

    return {
        "influencer": {
            "id": influencer.id,
            "name": user.name if user else influencer.display_name,
            "display_name": influencer.display_name,
            "bio": influencer.bio,
            "profile_image_url": sign_url(influencer.profile_picture_url),
            "instagram_handle": influencer.instagram_handle,
            "tiktok_handle": influencer.tiktok_handle,
            "youtube_channel": influencer.youtube_channel
        },
        "products": products_data
    }


# ============================================================================
# CLICK TRACKING
# ============================================================================

@router.get("/track-click")
async def track_affiliate_click(
    ref: str,
    product_slug: str,
    request: Request,
    db: Session = Depends(get_db)
):
    """
    Track affiliate link click.
    Called when customer clicks affiliate link.
    Sets cookie for attribution.
    """
    # Get affiliate link
    affiliate_link = db.query(AffiliateLink).filter(
        AffiliateLink.affiliate_code == ref
    ).first()

    if not affiliate_link:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Invalid affiliate code"
        )

    # Get product
    product = db.query(Product).filter(
        Product.slug == product_slug
    ).first()

    if not product:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Product not found"
        )

    # Record click
    click = AffiliateClick(
        id=generate_uuid(),
        affiliate_link_id=affiliate_link.id,
        influencer_id=affiliate_link.influencer_id,
        product_id=product.id,
        ip_address=request.client.host,
        user_agent=request.headers.get('user-agent'),
        referrer=request.headers.get('referer')
    )

    # Update link stats
    affiliate_link.clicks += 1
    affiliate_link.last_clicked_at = datetime.utcnow()

    # Update product stats
    product.total_clicks += 1

    try:
        db.add(click)
        db.commit()

        return SuccessResponse(
            success=True,
            message="Click tracked",
            data={
                "affiliate_code": ref,
                "product_slug": product_slug,
                "click_id": click.id
            }
        )
    except Exception as e:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to track click: {str(e)}"
        )


@router.get("/pending-approvals", response_model=List[AffiliateApprovalResponse])
async def get_pending_approvals(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Get pending affiliate applications for brand's products.
    Brand endpoint.
    """
    # Check if user is admin
    role_val = current_user.role.value if hasattr(current_user.role, 'value') else str(current_user.role)
    is_admin = can(current_user, "marketplace")

    if is_admin:
        # Admin gets ALL pending approvals
        approvals = db.query(AffiliateApproval).filter(
            AffiliateApproval.status == "pending"
        ).order_by(AffiliateApproval.applied_at.desc()).all()
    else:
        brand_profile = db.query(BrandProfile).filter(
            BrandProfile.user_id == current_user.id
        ).first()

        if not brand_profile:
            return []

        # Get all product IDs for this brand
        product_ids = db.query(Product.id).filter(
            Product.brand_profile_id == brand_profile.id
        ).all()
        product_ids = [p[0] for p in product_ids]

        # Get pending approvals for these products with influencer data
        approvals = db.query(AffiliateApproval).filter(
            AffiliateApproval.product_id.in_(product_ids),
            AffiliateApproval.status == "pending"
        ).order_by(AffiliateApproval.applied_at.desc()).all()

    # Enrich with user data
    result = []
    for approval in approvals:
        approval_dict = {
            "id": approval.id,
            "influencer_id": approval.influencer_id,
            "product_id": approval.product_id,
            "status": approval.status,
            "application_message": approval.application_message,
            "application_data": approval.application_data,
            "reviewed_at": approval.reviewed_at,
            "reviewed_by": approval.reviewed_by,
            "rejection_reason": approval.rejection_reason,
            "applied_at": approval.applied_at,
            "approved_at": approval.approved_at,
            "created_at": approval.created_at,
            "updated_at": approval.updated_at,
        }

        # Get influencer profile with user data
        if approval.influencer:
            user = db.query(User).filter(User.id == approval.influencer.user_id).first()
            approval_dict["influencer"] = {
                "id": approval.influencer.id,
                "user_id": approval.influencer.user_id,
                "name": user.name if user else None,
                "email": user.email if user else None,
                "display_name": approval.influencer.display_name,
                "phone_number": approval.influencer.whatsapp_number,
                "instagram_handle": approval.influencer.instagram_handle,
                "instagram_followers": approval.influencer.instagram_followers,
                "instagram_engagement_rate": approval.influencer.instagram_engagement_rate,
                "tiktok_handle": approval.influencer.tiktok_handle,
                "tiktok_followers": approval.influencer.tiktok_followers,
                "youtube_channel": approval.influencer.youtube_channel,
                "youtube_subscribers": approval.influencer.youtube_subscribers,
                "rating": approval.influencer.rating,
            }

        result.append(approval_dict)

    return result
