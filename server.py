# FastAPI Server with User Authentication and Brand Management

from fastapi import FastAPI, HTTPException, Depends, status, Request, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from pydantic import BaseModel, EmailStr, validator
from sqlalchemy.orm import Session, joinedload
from sqlalchemy import func
from typing import Dict, Any, List, Optional
from datetime import datetime, timedelta
import logging
import os
from dotenv import load_dotenv

# Import database and auth utilities
from database.config import get_db, init_db, SessionLocal
from auth.staff import STAFF_ROLES, areas_of, can, is_staff, require_area, role_of
from database.models import User, Brand, Content, SubscriptionTier, SubscriptionStatus, ContentStatus, UserRole, UserType, Usage, Trend, Transaction, PaymentStatus, generate_uuid, GenerationFailure, ExternalService
from auth.utils import (
    verify_password,
    get_password_hash,
    create_access_token,
    decode_access_token,
    Token
)
from database.marketplace_models import (
    Wallet, WalletTransaction, WalletTransactionTypeDB, 
    WalletTransactionStatusDB, Notification, InfluencerProfile
)
from core.sheets_handler import SheetsHandler
from core.generator import ContentGenerator
from config.personas import PERSONAS
from core.paystack_service import PaystackService, PaystackConfig, PaystackWebhookHandler
from core.posthog_service import init_posthog, shutdown_posthog, track_event, identify_user
from core.error_middleware import (
    ErrorTrackingMiddleware,
    http_exception_handler,
    validation_exception_handler
)

# Import marketplace routers (v2 API)
from routers.influencers import router as influencers_router
from routers.packages import router as packages_router
from routers.wallet import router as wallet_router
from routers.campaigns import router as campaigns_router
from routers.reviews import router as reviews_router
from routers.notifications import router as notifications_router
from routers.disputes import router as disputes_router
from routers.analytics import router as analytics_router
from routers.open_campaigns import router as open_campaigns_router
from routers.campaign_content import router as campaign_content_router
from routers.proof_of_work import router as proof_of_work_router
from routers.admin_withdrawals import router as admin_withdrawals_router
from routers.payment_methods import router as payment_methods_router
from routers.bids import router as bids_router

# Import affiliate commerce routers
from routers.brand_profiles import router as brand_profiles_router
from routers.products import router as products_router
from routers.search import router as search_router
from routers.shop_analytics import router as shop_analytics_router
from routers.me import router as me_router
from routers.saved import router as saved_router
from routers.email_verification import router as email_verification_router
from routers.password_reset import router as password_reset_router
from routers.affiliate import router as affiliate_router
from routers.orders import router as orders_router
from routers.whatsapp_orders import router as whatsapp_orders_router
from routers.affiliate_analytics import router as affiliate_analytics_router
from routers.digital_products import router as digital_products_router
from routers.tumanasi import router as tumanasi_router
from routers.system_categories import router as system_categories_router
from routers.external import router as external_router
from routers.seo import router as seo_router
from routers.social_admin import router as social_admin_router
from routers.feeds import router as feeds_router
from routers.travel import router as travel_router
from routers.push import router as push_router


load_dotenv()

logger = logging.getLogger(__name__)

app = FastAPI(
    title="Dexter API",
    description="AI Content Marketing Platform API",
    version="1.0.0"
)

@app.on_event("startup")
def startup_event():
    # Initialize database tables using SQLAlchemy create_all
    # This is safer than Alembic auto-migrations which can fail if tables exist
    init_db()
    
    # Import marketplace models to ensure they're created
    try:
        from database import marketplace_models, affiliate_models
        from database.config import engine
        from database.models import Base
        Base.metadata.create_all(bind=engine)
        print("✅ Database tables initialized (including affiliate commerce)!")
    except Exception as e:
        print(f"⚠️ Tables init warning: {e}")

    # Import tumanasi models to ensure tables are created
    try:
        from database import tumanasi_models
        from database.config import engine
        from database.models import Base
        Base.metadata.create_all(bind=engine)
        # Auto-seed zones if empty
        from seed_tumanasi_zones import seed as seed_zones
        seed_zones()
        print("✅ Tumanasi tables ready!")
    except Exception as e:
        print(f"⚠️ Tumanasi init warning: {e}")
        
    # Auto-seed system categories
    try:
        from seed_categories import seed_categories
        seed_categories()
        print("✅ System categories ready!")
    except Exception as e:
        print(f"⚠️ Category seeding warning: {e}")

    # Initialize PostHog analytics
    try:
        init_posthog()
    except Exception as e:
        print(f"⚠️ PostHog init warning: {e}")

    # Seed Admin User and Brands
    db = SessionLocal()
    try:
        admin_email = os.getenv("ADMIN_USER", "info@vitaldigitalmedia.net")
        admin_pass = os.getenv("ADMIN_PASS")  # no default: a known password is an open door

        # Check if admin exists - use raw SQL to avoid enum conversion issues
        admin = None
        try:
            admin = db.query(User).filter(User.email == admin_email).first()
        except Exception as enum_error:
            # If we get an enum error, database has old enum types
            # Skip seeding until database migration is run
            if "enum" in str(enum_error).lower() or "lookuperror" in str(enum_error).lower():
                print(f"⚠️ Skipping seeding - database has old enum types. Run migration first: alembic upgrade head")
                db.close()
                return
            else:
                raise

        if not admin and not admin_pass:
            print("ℹ️ No admin account seeded: set ADMIN_PASS to create one")
        elif not admin:
            print(f"🌱 Seeding Admin User: {admin_email}")
            admin = User(
                email=admin_email,
                password_hash=get_password_hash(admin_pass),
                name="Dexter Admin",
                role=UserRole.ADMIN,
                user_type=UserType.ADMIN,  # Explicitly set user_type
                subscription_tier=SubscriptionTier.AGENCY,
                subscription_status=SubscriptionStatus.ACTIVE
            )
            db.add(admin)
            db.commit()
            db.refresh(admin)
            
        # Seed Predefined Brands (owned by Admin)
        for key, data in (PERSONAS.items() if admin else []):
            existing_brand = db.query(Brand).filter(Brand.name == data["name"], Brand.user_id == admin.id).first()
            if not existing_brand:
                print(f"🌱 Seeding Brand: {data['name']}")
                brand = Brand(
                    user_id=admin.id,
                    name=data["name"],
                    industry="General", # Default
                    description=data.get("role", "Predefined Brand"),
                    voice=data.get("voice", "Professional"),
                    content_focus=data.get("content_focus", []),
                    hashtags=data.get("hashtags", []),
                    is_active=True
                )
                db.add(brand)
        
        db.commit()
        
    except Exception as e:
        print(f"⚠️ Seeding failed: {e}")
        db.rollback()
    finally:
        db.close()

    # Initialize Scheduler for Trend Updates
    from apscheduler.schedulers.background import BackgroundScheduler
    from core.trend_service import TrendService
    
    def scheduled_trend_refresh():
        print("⏰ Running scheduled trend refresh...")
        db = SessionLocal()
        try:
            service = TrendService(db)
            service.fetch_and_store_trends()
        except Exception as e:
            print(f"❌ Scheduled trend refresh failed: {e}")
        finally:
            db.close()

    def scheduled_social_tick():
        # Both server processes run this. The poster claims each slot in the
        # database first, so a second run does not post it again.
        db = SessionLocal()
        try:
            from services.social.poster import tick
            tick(db)
        except Exception as exc:
            print(f"social tick failed: {type(exc).__name__}")
        finally:
            db.close()

    scheduler = BackgroundScheduler()
    scheduler.add_job(scheduled_trend_refresh, 'interval', hours=1)
    scheduler.add_job(scheduled_social_tick, 'interval', minutes=5)
    scheduler.start()
    print("✅ Scheduler started: trends every hour, social every five minutes.")


@app.on_event("shutdown")
def shutdown_event():
    """Cleanup tasks on server shutdown"""
    print("🔄 Shutting down server...")

    # Shutdown PostHog client and flush remaining events
    try:
        shutdown_posthog()
    except Exception as e:
        print(f"⚠️ PostHog shutdown warning: {e}")


# CORS Setup - Allow specific origins with credentials
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173",
        "http://localhost:5174",
        "http://localhost:5175",
        "http://192.168.64.1:5173",
        "http://192.168.64.1:5174",
        "http://192.168.64.1:5175",
        "https://dexter.vitaldigitalmedia.net",
        "https://shop.vitaldigitalmedia.net",
        "https://volt254.co.ke",
        "https://www.volt254.co.ke",
        "https://tumanasi.vitaldigitalmedia.net",
        "https://nseacademy.vitaldigitalmedia.net",
        "https://nseacademy-cms.vitaldigitalmedia.net",
        "https://nseacademy-admin.vitaldigitalmedia.net",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["*", "X-Total-Count"],
)

# Add Error Tracking Middleware
app.add_middleware(ErrorTrackingMiddleware)

# Add Custom Exception Handlers
from fastapi.exceptions import HTTPException, RequestValidationError

app.add_exception_handler(HTTPException, http_exception_handler)
app.add_exception_handler(RequestValidationError, validation_exception_handler)



# ============================================================================
# MARKETPLACE ROUTERS (v2 API)
# ============================================================================
# Mount new modular routers under /api/v2 for marketplace features
# Keeps backward compatibility with existing /api endpoints
app.include_router(influencers_router, prefix="/api/v2")
app.include_router(packages_router, prefix="/api/v2")
app.include_router(wallet_router, prefix="/api/v2")
app.include_router(campaigns_router, prefix="/api/v2")
app.include_router(reviews_router, prefix="/api/v2")
app.include_router(notifications_router, prefix="/api/v2")
app.include_router(disputes_router, prefix="/api/v2")
app.include_router(analytics_router, prefix="/api/v2")
app.include_router(open_campaigns_router, prefix="/api/v2")
app.include_router(campaign_content_router, prefix="/api/v2")
app.include_router(proof_of_work_router, prefix="/api/v2")
app.include_router(admin_withdrawals_router, prefix="/api/v2")
app.include_router(payment_methods_router, prefix="/api/v2")
app.include_router(bids_router, prefix="/api/v2")

# ============================================================================
# AFFILIATE COMMERCE ROUTERS (Affiliate links use /api directly)
# ============================================================================
app.include_router(brand_profiles_router)  # /api/brand-profiles
app.include_router(products_router)  # /api/products
app.include_router(search_router)  # /api/search
app.include_router(shop_analytics_router)  # /api/events, /api/admin/shop-analytics, travel-analytics
app.include_router(me_router)
app.include_router(saved_router)               # /api/me/saved
app.include_router(email_verification_router)
app.include_router(password_reset_router)       # /api/auth/password/forgot, /reset
app.include_router(affiliate_router)  # /api/affiliate
app.include_router(orders_router)  # /api/orders
app.include_router(whatsapp_orders_router)  # /api/orders/whatsapp
app.include_router(affiliate_analytics_router)  # /api/affiliate-analytics
app.include_router(digital_products_router)  # /api/digital-products
app.include_router(tumanasi_router)            # /api/tumanasi
app.include_router(system_categories_router, prefix="/api") # /api/categories
app.include_router(external_router)            # /api/external
app.include_router(seo_router)                 # /seo/sitemap.xml, /seo/llms.txt, crawler HTML
app.include_router(social_admin_router)        # /api/admin/connections, /social, /status-kit
app.include_router(feeds_router)               # /seo/feeds/*.csv for catalog ads, /api/admin/feeds
app.include_router(travel_router)              # /api/travel/car-hire (gari_me), /api/travel/stays (Mahali Stays)
app.include_router(push_router)                # /api/push/devices (app), /api/admin/push/* (admin sends)


# Security
security = HTTPBearer()

# Pydantic Models
class UserRegister(BaseModel):
    email: EmailStr
    password: str
    name: str
    user_type: Optional[str] = "brand" # brand or influencer

    @validator('user_type')
    def only_public_account_types(cls, v):
        value = (v or "brand").lower()
        if value not in ("brand", "influencer"):
            raise ValueError("Account type must be brand or influencer")
        return value
    
    @validator('password')
    def password_strength(cls, v):
        if len(v) < 8:
            raise ValueError('Password must be at least 8 characters long')
        return v

class UserLogin(BaseModel):
    email: EmailStr
    password: str

class UserUpdate(BaseModel):
    name: Optional[str] = None
    email: Optional[EmailStr] = None
    password: Optional[str] = None
    current_password: Optional[str] = None  # required to change the email or the password
    user_type: Optional[str] = None
    
    @validator('password')
    def password_strength(cls, v):
        if v and len(v) < 8:
            raise ValueError('Password must be at least 8 characters long')
        return v

class BrandCreate(BaseModel):
    name: str
    industry: Optional[str] = None
    description: Optional[str] = None
    voice: Optional[str] = "professional"
    content_focus: Optional[List[str]] = []
    hashtags: Optional[List[str]] = []
    custom_instructions: Optional[str] = None

class BrandUpdate(BaseModel):
    name: Optional[str] = None
    industry: Optional[str] = None
    description: Optional[str] = None
    voice: Optional[str] = None
    content_focus: Optional[List[str]] = None
    hashtags: Optional[List[str]] = None
    custom_instructions: Optional[str] = None
    is_active: Optional[bool] = None

class ContentUpdate(BaseModel):
    tweet: Optional[str] = None
    facebook_post: Optional[str] = None
    status: Optional[str] = None
    scheduled_at: Optional[datetime] = None

class ContentSchedule(BaseModel):
    scheduled_at: datetime

# Dependency to get current user from JWT token
async def get_current_user(
    credentials: HTTPAuthorizationCredentials = Depends(security),
    db: Session = Depends(get_db)
) -> User:
    """
    Validate JWT token and return current user.
    """
    token = credentials.credentials
    token_data = decode_access_token(token)
    
    if token_data is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid authentication credentials",
            headers={"WWW-Authenticate": "Bearer"},
        )
    
    user = db.query(User).filter(User.email == token_data.email).first()
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User not found"
        )
    
    return user

# Health Check
@app.get("/")
def root():
    return {
        "message": "Dexter API",
        "version": "1.0.0",
        "status": "running"
    }

@app.get("/health")
def health_check():
    return {"status": "healthy"}

# ============================================================================
# AUTHENTICATION ENDPOINTS
# ============================================================================

@app.post("/api/auth/register", response_model=Token)
def register(user_data: UserRegister, db: Session = Depends(get_db)):
    """
    Register a new user.
    Returns JWT token on success.
    """
    # Check if user already exists
    existing_user = db.query(User).filter(User.email == user_data.email).first()
    if existing_user:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Email already registered"
        )
    
    # Create new user
    hashed_password = get_password_hash(user_data.password)
    new_user = User(
        email=user_data.email,
        password_hash=hashed_password,
        name=user_data.name,
        user_type=user_data.user_type or UserType.BRAND,
        subscription_tier=SubscriptionTier.FREE,
        subscription_status=SubscriptionStatus.TRIAL,
        trial_ends_at=datetime.utcnow() + timedelta(days=14)
    )
    
    db.add(new_user)
    db.commit()
    db.refresh(new_user)

    # Track user registration in PostHog
    try:
        identify_user(
            user_id=str(new_user.id),
            properties={
                "email": new_user.email,
                "name": new_user.name,
                "user_type": new_user.user_type.value if hasattr(new_user.user_type, 'value') else str(new_user.user_type),
                "subscription_tier": new_user.subscription_tier.value if hasattr(new_user.subscription_tier, 'value') else str(new_user.subscription_tier),
                "created_at": new_user.created_at.isoformat() if new_user.created_at else None,
            }
        )
        track_event(
            event_name="user_registered",
            distinct_id=str(new_user.id),
            properties={
                "email": new_user.email,
                "user_type": new_user.user_type.value if hasattr(new_user.user_type, 'value') else str(new_user.user_type),
                "subscription_tier": new_user.subscription_tier.value if hasattr(new_user.subscription_tier, 'value') else str(new_user.subscription_tier),
            }
        )
    except Exception as e:
        print(f"⚠️ PostHog tracking failed: {e}")

    # Create access token
    access_token = create_access_token(
        data={"sub": new_user.email, "user_id": new_user.id}
    )

    return {"access_token": access_token, "token_type": "bearer"}

@app.post("/api/auth/login", response_model=Token)
def login_new(credentials: UserLogin, db: Session = Depends(get_db)):
    """
    Login with email and password.
    Returns JWT token on success.
    """
    user = db.query(User).filter(User.email == credentials.email).first()

    if not user or not verify_password(credentials.password, user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect email or password"
        )

    # Track user login in PostHog
    try:
        track_event(
            event_name="user_logged_in",
            distinct_id=str(user.id),
            properties={
                "email": user.email,
                "user_type": user.user_type.value if hasattr(user.user_type, 'value') else str(user.user_type),
            }
        )
    except Exception as e:
        print(f"⚠️ PostHog tracking failed: {e}")

    # Create access token
    access_token = create_access_token(
        data={"sub": user.email, "user_id": user.id}
    )

    return {"access_token": access_token, "token_type": "bearer"}

@app.get("/api/auth/me")
def get_current_user_info(current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """
    Get current user information with simple usage stats.
    """
    usage = db.query(Usage).filter(
        Usage.user_id == current_user.id,
        Usage.month == datetime.utcnow().strftime("%Y-%m")
    ).first()
    
    current_usage = usage.content_generated_count if (usage and usage.content_generated_count is not None) else 0
    
    return {
        "id": current_user.id,
        "email": current_user.email,
        "name": current_user.name,
        "role": current_user.role,
        "areas": areas_of(current_user),
        "user_type": current_user.user_type,
        "subscription_tier": current_user.subscription_tier,
        "subscription_status": current_user.subscription_status,
        "trial_ends_at": current_user.trial_ends_at,
        "created_at": current_user.created_at,
        "influencer_id": db.query(InfluencerProfile.id).filter(InfluencerProfile.user_id == current_user.id).scalar() if current_user.user_type == UserType.INFLUENCER else None,
        "usage": {
            "current": current_usage,
            "limit": current_user.content_limit
        }
    }

# ============================================================================
# BILLING & SUBSCRIPTION ENDPOINTS (Paystack / Kenya)
# ============================================================================

@app.get("/api/billing/plans")
def get_billing_plans():
    """
    Get available subscription plans (KES).
    """
    return PaystackService.get_all_plans()

class SubscriptionRequest(BaseModel):
    plan_id: str
    callback_url: Optional[str] = "https://dexter.vitaldigitalmedia.net/dashboard/billing/callback"

@app.post("/api/billing/subscribe")
def subscribe_to_plan(
    request: SubscriptionRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """
    Initialize a subscription transaction.
    """
    plan = PaystackService.get_plan_details(request.plan_id)
    if not plan:
        raise HTTPException(status_code=400, detail="Invalid plan ID")
    
    service = PaystackService()
    
    # Amount is in kobo (cents)
    amount = plan["amount"]
    
    try:
        # Initialize transaction with Paystack
        response = service.initialize_transaction(
            email=current_user.email,
            amount=amount,
            plan_id=request.plan_id,
            user_id=current_user.id,
            callback_url=request.callback_url,
            metadata={
                "user_id": current_user.id,
                "plan_id": request.plan_id,
                "plan_name": plan["name"],
                "amount": amount
            }
        )
        
        # Record Pending Transaction
        new_tx = Transaction(
            id=generate_uuid(),
            user_id=current_user.id,
            reference=response['data']['reference'],
            amount=amount / 100, # Store as main currency unit (KES) not kobo
            currency='KES',
            status=PaymentStatus.PENDING,
            plan_id=request.plan_id,
            provider='paystack',
            metadata_json=response
        )
        db.add(new_tx)
        db.commit()
        
        return response
    except Exception as e:
        print(f"Subscription Error: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/api/billing/verify/{reference}")
def verify_payment(
    reference: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """
    Verify a payment reference.
    """
    service = PaystackService()
    try:
        verification = service.verify_transaction(reference)
        
        if verification["status"] == True and verification["data"]["status"] == "success":
            # Update User Subscription
            metadata = verification["data"]["metadata"]
            plan_id = metadata.get("plan_id")
            
            plan = PaystackService.get_plan_details(plan_id) if plan_id else None
            paid = int(verification["data"].get("amount") or 0)
            if plan_id and (str(metadata.get("user_id")) != str(current_user.id) or not plan or paid < plan["amount"]
                            or (verification["data"].get("currency") or "").upper() != "KES"):
                raise HTTPException(status_code=400, detail="This payment does not match your account and plan")

            if plan_id:
                # Map plan_id to SubscriptionTier
                tier_map = {
                    "day_pass": SubscriptionTier.STARTER,
                    "free": SubscriptionTier.FREE,
                    "starter": SubscriptionTier.STARTER,
                    "professional": SubscriptionTier.PROFESSIONAL,
                    "agency": SubscriptionTier.AGENCY
                }
                
                if plan_id in tier_map:
                    current_user.subscription_tier = tier_map[plan_id]
                    current_user.subscription_status = SubscriptionStatus.ACTIVE
                    
                    # Handle Day Pass Expiry (24 hours)
                    if plan_id == "day_pass":
                         # Counted from when it was bought, so checking the same payment again adds nothing.
                         bought = db.query(Transaction).filter(Transaction.reference == reference,
                                                               Transaction.user_id == current_user.id).first()
                         start = bought.created_at if bought and bought.created_at else datetime.utcnow()
                         current_user.trial_ends_at = start + timedelta(days=1)
                    
                    # Here we would ideally store the Paystack customer/sub codes too
                    db.commit()
            
            return {"status": "success", "data": verification["data"]}
        else:
             return {"status": "success", "data": verification["data"]}
        
    except HTTPException:
        raise
    except Exception as e:
        print(f"Verification Error: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/api/billing/transactions")
def get_user_transactions(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """
    Get current user's transaction history.
    """
    transactions = db.query(Transaction).filter(
        Transaction.user_id == current_user.id
    ).order_by(Transaction.created_at.desc()).all()
    
    return transactions

@app.post("/api/billing/webhook")
async def paystack_webhook(request: Request, db: Session = Depends(get_db)):
    """
    Handle Paystack webhooks
    """
    # Verify signature
    signature = request.headers.get("x-paystack-signature")
    if not signature:
        raise HTTPException(status_code=400, detail="No signature")
    
    body = await request.body()
    secret = os.getenv("PAYSTACK_SECRET_KEY", "")
    
    if not PaystackWebhookHandler.verify_webhook(body, signature, secret):
        raise HTTPException(status_code=400, detail="Invalid signature")
    
    event = await request.json()
    event_type = event.get("event")
    data = event.get("data", {})
    
    print(f"🔔 Paystack Webhook received: {event_type}")
    
    # Extract reference
    reference = data.get("reference")
    
    if event_type == "charge.success":
        # Handle successful charge
        info = PaystackWebhookHandler.handle_charge_success(data)
        user_email = info.get("customer_email")
        metadata = info.get("metadata", {})
        is_wallet_deposit = metadata.get("type") == "wallet_deposit"
        
        # Update Transaction Status (Legacy/Subscription Table)
        if reference:
            tx = db.query(Transaction).filter(Transaction.reference == reference).first()
            if tx:
                tx.status = PaymentStatus.SUCCESS
                tx.updated_at = datetime.utcnow()
                # Update user_id if missing (e.g. from metadata)
                if not tx.user_id and "user_id" in metadata:
                     tx.user_id = metadata.get("user_id")
                db.commit()
                print(f"✅ Transaction {reference} marked SUCCESS")
        
        # Handle Wallet Deposit (Marketplace Table)
        if is_wallet_deposit:
            if reference:
                wallet_tx = db.query(WalletTransaction).filter(
                    WalletTransaction.external_id == reference
                ).first()
                
                if wallet_tx and wallet_tx.status != WalletTransactionStatusDB.COMPLETED:
                    wallet_tx.status = WalletTransactionStatusDB.COMPLETED
                    wallet_tx.completed_at = datetime.utcnow()
                    
                    wallet = db.query(Wallet).filter(Wallet.id == wallet_tx.to_wallet_id).first()
                    if wallet:
                        wallet.balance += wallet_tx.amount
                        print(f"✅ Credited wallet {wallet.id} with {wallet_tx.amount} from deposit {reference}")
                        
                        # Notify user
                        notif = Notification(
                            user_id=wallet.user_id,
                            title="Wallet Deposited",
                            message=f"Your deposit of KES {wallet_tx.amount / 100:,.2f} was successful.",
                            type="wallet",
                            read=False
                        )
                        db.add(notif)
            
            db.commit()
            return {"status": "success", "message": "Wallet deposit processed"}

        # Handle Subscriptions (If not a wallet deposit)
        if user_email:
            user = db.query(User).filter(User.email == user_email).first()
            if user:
                # Ensure active status and update tier
                user.subscription_status = SubscriptionStatus.ACTIVE
                
                # Check metadata for plan info
                if "plan_name" in metadata:
                    plan_name = metadata.get("plan_name", "").lower()
                    
                    # Map plan names to tiers
                    if "day pass" in plan_name or "day_pass" in plan_name:
                        user.subscription_tier = SubscriptionTier.DAY_PASS
                        # Set 24 hour expiry
                        user.trial_ends_at = datetime.utcnow() + timedelta(hours=24)
                    elif "starter" in plan_name:
                        user.subscription_tier = SubscriptionTier.STARTER
                    elif "professional" in plan_name:
                        user.subscription_tier = SubscriptionTier.PROFESSIONAL
                    elif "agency" in plan_name:
                        user.subscription_tier = SubscriptionTier.AGENCY
                
                db.commit()
                print(f"✅ Activated subscription for {user_email} to {user.subscription_tier}")
                    
    elif event_type == "subscription.disable":
        # Handle cancellation
        email = data.get("customer", {}).get("email")
        if email:
            user = db.query(User).filter(User.email == email).first()
            if user:
                user.subscription_status = SubscriptionStatus.CANCELLED
                db.commit()
                print(f"⚠️ Cancelled subscription for {email}")
    
    elif event_type == "transfer.success":
        # Handle successful withdrawal
        transfer_code = data.get("transfer_code")
        if transfer_code:
            withdrawal = db.query(WalletTransaction).filter(
                WalletTransaction.external_id == transfer_code,
                WalletTransaction.transaction_type == WalletTransactionTypeDB.WITHDRAWAL
            ).first()
            
            if withdrawal and withdrawal.status != WalletTransactionStatusDB.COMPLETED:
                withdrawal.status = WalletTransactionStatusDB.COMPLETED
                withdrawal.completed_at = datetime.utcnow()
                
                # Release the hold and deduct balance
                wallet = db.query(Wallet).filter(Wallet.id == withdrawal.from_wallet_id).first()
                if wallet:
                    wallet.hold_balance -= withdrawal.amount
                    wallet.balance -= withdrawal.amount
                    
                    # Notify user
                    notif = Notification(
                        user_id=wallet.user_id,
                        title="Withdrawal Processed",
                        message=f"Your withdrawal of KES {withdrawal.net_amount / 100:,.0f} has been successfully processed to your account.",
                        type="wallet",
                        read=False
                    )
                    db.add(notif)
                    
                db.commit()
                print(f"✅ Withdrawal {transfer_code} marked SUCCESS and balance deducted")
                
    elif event_type in ["transfer.failed", "transfer.reversed"]:
        # Handle failed withdrawal (refund to available balance)
        transfer_code = data.get("transfer_code")
        if transfer_code:
            withdrawal = db.query(WalletTransaction).filter(
                WalletTransaction.external_id == transfer_code,
                WalletTransaction.transaction_type == WalletTransactionTypeDB.WITHDRAWAL
            ).first()
            
            if withdrawal and withdrawal.status == WalletTransactionStatusDB.PROCESSING:
                withdrawal.status = WalletTransactionStatusDB.FAILED
                
                # Release the hold (balance already includes it, so just decrement hold_balance)
                wallet = db.query(Wallet).filter(Wallet.id == withdrawal.from_wallet_id).first()
                if wallet:
                    wallet.hold_balance -= withdrawal.amount
                    # available balance (balance - hold_balance) increases automatically
                
                # Notify user
                if wallet and wallet.user_id:
                    notif = Notification(
                        user_id=wallet.user_id,
                        title="Withdrawal Failed",
                        message=f"Your withdrawal of KES {withdrawal.net_amount / 100:,.0f} failed and funds have been returned to your wallet.",
                        type="wallet",
                        read=False
                    )
                    db.add(notif)
                
                db.commit()
                print(f"❌ Withdrawal {transfer_code} marked FAILED and hold released")

    return {"status": "received"}
@app.get("/api/v2/config")
def get_app_config():
    from config.app_config import PLATFORM_FEE_PERCENT, MIN_WITHDRAWAL_AMOUNT_CENTS
    return {
        "platform_fee_percent": PLATFORM_FEE_PERCENT,
        "min_withdrawal_amount": MIN_WITHDRAWAL_AMOUNT_CENTS,
        "currency": "KES"
    }

@app.put("/api/auth/profile")
def update_profile(
    user_data: UserUpdate,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """
    Update user profile. A signed-in session alone cannot change the email or password.
    """
    new_email = bool(user_data.email) and user_data.email != current_user.email
    if new_email or user_data.password:
        if not user_data.current_password:
            raise HTTPException(status_code=400, detail="Enter your current password to change your email or password")
        if not verify_password(user_data.current_password, current_user.password_hash):
            raise HTTPException(status_code=400, detail="Current password is incorrect")

    if user_data.name:
        current_user.name = user_data.name
        
    if new_email:
        # Check uniqueness
        exists = db.query(User).filter(User.email == user_data.email).first()
        if exists:
            raise HTTPException(status_code=400, detail="Email already taken")
        current_user.email = user_data.email
        # A new address has to be confirmed again.
        current_user.email_verified_at = None
        current_user.email_code_hash = None
            
    if user_data.password:
        current_user.password_hash = get_password_hash(user_data.password)

    if user_data.user_type:
        wanted = user_data.user_type.lower()
        held = str(getattr(current_user.user_type, "value", current_user.user_type) or "").lower()
        if wanted != held:  # screens send the current type back; only a change needs checking
            if wanted not in ("brand", "influencer"):
                raise HTTPException(status_code=403, detail="Account type must be brand or influencer")
            current_user.user_type = UserType(wanted)
        
    db.commit()
    db.refresh(current_user)
    
    result = {"status": "success", "message": "Profile updated"}
    if new_email:
        # Sessions are tied to the email address, so hand this one a new token or it is signed out.
        result["access_token"] = create_access_token(data={"sub": current_user.email, "user_id": current_user.id})
    return result

@app.get("/api/admin/transactions", dependencies=[Depends(require_area("money"))])
def get_admin_transactions(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """
    Get all transactions (Admin).
    Mocked for MVP since we don't store transaction logs in DB yet.
    """
        
    # In a full systems, query Payment/Transaction table
    return []

# ============================================================================
# BRAND MANAGEMENT ENDPOINTS
# ============================================================================

@app.get("/api/brands")
def get_brands(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """
    Get all brands for the current user.
    """
    brands = db.query(Brand).filter(Brand.user_id == current_user.id).all()
    return brands

@app.post("/api/brands", status_code=status.HTTP_201_CREATED)
def create_brand(
    brand_data: BrandCreate,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """
    Create a new brand for the current user.
    """
    # Check brand limit based on subscription tier
    brand_count = db.query(Brand).filter(Brand.user_id == current_user.id).count()
    
    limits = {
        SubscriptionTier.FREE: 1,
        SubscriptionTier.STARTER: 3,
        SubscriptionTier.PROFESSIONAL: 10,
        SubscriptionTier.AGENCY: float('inf')
    }
    
    if brand_count >= limits.get(current_user.subscription_tier, 1):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Brand limit reached for {current_user.subscription_tier} tier"
        )
    
    new_brand = Brand(
        user_id=current_user.id,
        name=brand_data.name,
        industry=brand_data.industry,
        description=brand_data.description,
        voice=brand_data.voice,
        content_focus=brand_data.content_focus,
        hashtags=brand_data.hashtags,
        custom_instructions=brand_data.custom_instructions
    )
    
    db.add(new_brand)
    db.commit()
    db.refresh(new_brand)
    
    return new_brand

@app.get("/api/brands/{brand_id}")
def get_brand(
    brand_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """
    Get a specific brand by ID.
    """
    query = db.query(Brand).filter(Brand.id == brand_id)
    if not can(current_user, "marketplace"):
        query = query.filter(Brand.user_id == current_user.id)
    brand = query.first()
    
    if not brand:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Brand not found"
        )
    
    return brand

@app.put("/api/brands/{brand_id}")
def update_brand(
    brand_id: str,
    brand_data: BrandUpdate,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """
    Update a brand.
    """
    brand = db.query(Brand).filter(
        Brand.id == brand_id,
        Brand.user_id == current_user.id
    ).first()
    
    if not brand:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Brand not found"
        )
    
    # Update fields
    update_data = brand_data.dict(exclude_unset=True)
    for field, value in update_data.items():
        setattr(brand, field, value)
    
    db.commit()
    db.refresh(brand)
    
    return brand

@app.delete("/api/brands/{brand_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_brand(
    brand_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """
    Delete a brand.
    """
    brand = db.query(Brand).filter(
        Brand.id == brand_id,
        Brand.user_id == current_user.id
    ).first()
    
    if not brand:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Brand not found"
        )
    
    db.delete(brand)
    db.commit()
    
    return None

# ============================================================================
# CONTENT ENDPOINTS
# ============================================================================

@app.get("/api/brands/{brand_id}/content")
def get_brand_content(
    brand_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """
    Get all content for a specific brand.
    """
    # Verify brand ownership
    query = db.query(Brand).filter(Brand.id == brand_id)
    if not can(current_user, "marketplace"):
        query = query.filter(Brand.user_id == current_user.id)
    brand = query.first()
    
    if not brand:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Brand not found"
        )
    
    content = db.query(Content).filter(Content.brand_id == brand_id).order_by(Content.generated_at.desc()).all()
    return content

@app.put("/api/content/{content_id}")
def update_content_item(
    content_id: str,
    content_data: ContentUpdate,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """
    Update a content item.
    """
    content = db.query(Content).join(Brand).filter(
        Content.id == content_id,
        Brand.user_id == current_user.id
    ).first()
    
    if not content:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Content not found"
        )
    
    # Update fields
    update_data = content_data.dict(exclude_unset=True)
    for field, value in update_data.items():
        setattr(content, field, value)
    
    if content_data.status == "approved":
        content.approved_at = datetime.utcnow()
    
    db.commit()
    db.refresh(content)
    
    return content

@app.post("/api/content/{content_id}/schedule")
def schedule_content(
    content_id: str,
    schedule_data: ContentSchedule,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """
    Schedule content for future publishing.
    """
    content = db.query(Content).join(Brand).filter(
        Content.id == content_id,
        Brand.user_id == current_user.id
    ).first()
    
    if not content:
        raise HTTPException(status_code=404, detail="Content not found")
        
    content.scheduled_at = schedule_data.scheduled_at
    content.status = ContentStatus.APPROVED
    
    db.commit()
    db.refresh(content)
    
    return content

# ============================================================================
# TRENDS & GENERATION ENDPOINTS
# ============================================================================

class GenerateRequest(BaseModel):
    trend: str
    trend_id: Optional[str] = None

@app.get("/api/trends")
def get_trends(
    limit: int = 20,
    db: Session = Depends(get_db)
):
    """
    Get latest trends from the database.
    This is a public endpoint for the landing page.
    """
    try:
        from core.trend_service import TrendService
        service = TrendService(db)
        return service.get_latest_trends(limit)
    except Exception as e:
        # Return empty list if trends table doesn't exist or other error
        print(f"⚠️ Trends error: {e}")
        return []

@app.post("/api/trends/refresh", dependencies=[Depends(require_area("marketplace"))])
def refresh_trends(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """
    Trigger a fresh fetch of trends (Admin only).
    """
    
    from core.trend_service import TrendService
    service = TrendService(db)
    trends = service.fetch_and_store_trends()
    return {"status": "success", "count": len(trends)}

@app.post("/api/generate/{brand_id}")
def generate_content_on_demand(
    brand_id: str,
    request: GenerateRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """
    Generate content for a specific brand and trend.
    """
    # 1. Verify Brand Ownership
    query = db.query(Brand).filter(Brand.id == brand_id)
    if not can(current_user, "marketplace"):
        query = query.filter(Brand.user_id == current_user.id)
    brand = query.first()
    
    if not brand:
        raise HTTPException(status_code=404, detail="Brand not found")

    # 1.5. Check Monthly Limit (Exempt Admins)
    if not can(current_user, "marketplace"):
        usage = db.query(Usage).filter(
            Usage.user_id == current_user.id,
            Usage.month == datetime.utcnow().strftime("%Y-%m")
        ).first()
        
        current_count = usage.content_generated_count if (usage and usage.content_generated_count is not None) else 0
        if current_count >= current_user.content_limit:
            raise HTTPException(
                status_code=403, 
                detail=f"Monthly content limit reached ({current_user.content_limit} posts). Upgrade your plan to generate more."
            )
    
    # 2. Prepare Persona for AI
    persona = {
        "name": brand.name,
        "role": brand.industry or "Brand",
        "voice": brand.voice,
        "content_focus": brand.content_focus or [],
        "key_message": brand.description,
        "hashtags": brand.hashtags or []
    }
    
    # 3. Generate Content
    try:
        generator = ContentGenerator()
        content_data = generator.generate_content(request.trend, persona)
        
        if not content_data:
            raise Exception("Content generation returned empty")
            
    except Exception as e:
        # Log failure
        failure = GenerationFailure(
            brand_id=brand.id,
            trend=request.trend,
            error_message=str(e)
        )
        db.add(failure)
        db.commit()
        print(f"❌ Generation failed: {e}")
        raise HTTPException(status_code=500, detail="Content generation failed. Our team has been notified.")
    
    # 4. Save to Database
    new_content = Content(
        brand_id=brand.id,
        trend_id=request.trend_id,
        trend=request.trend,
        trend_category="On-Demand",
        tweet=content_data.get("tweet"),
        facebook_post=content_data.get("facebook_post"),
        instagram_reel_script=content_data.get("instagram_reel_script"),
        tiktok_idea=content_data.get("tiktok_idea"),
        status=ContentStatus.PENDING,
        generated_at=datetime.utcnow()
    )
    
    db.add(new_content)
    db.commit()
    db.refresh(new_content)
    
    # 5. Update Usage
    usage = db.query(Usage).filter(
        Usage.user_id == current_user.id,
        Usage.month == datetime.utcnow().strftime("%Y-%m")
    ).first()
    
    if not usage:
        usage = Usage(
            user_id=current_user.id,
            month=datetime.utcnow().strftime("%Y-%m"),
            content_generated_count=0,
            api_calls_count=0
        )
        db.add(usage)
    
    if usage.content_generated_count is None:
        usage.content_generated_count = 0
        
    usage.content_generated_count += 1
    db.commit()
    
    return {
        "id": new_content.id,
        "brand_id": new_content.brand_id,
        "trend_id": new_content.trend_id,
        "trend": new_content.trend,
        "tweet": new_content.tweet,
        "facebook_post": new_content.facebook_post,
        "instagram_reel_script": new_content.instagram_reel_script,
        "tiktok_idea": new_content.tiktok_idea,
        "status": new_content.status,
        "generated_at": new_content.generated_at,
        "scheduled_at": new_content.scheduled_at
    }

# ============================================================================
# LEGACY ENDPOINTS (Backward Compatibility)
# ============================================================================

def account_summary(user: User) -> dict:
    """What staff screens need about an account. Rows are never sent as they are: they hold the password hash."""
    return {
        field: getattr(user, field)
        for field in ("id", "name", "email", "role", "user_type", "subscription_tier", "subscription_status",
                      "created_at")
    }


@app.get("/api/admin/users", dependencies=[Depends(require_area("users"))])
def get_all_users(
    search: Optional[str] = None,
    user_type: Optional[str] = None,
    role: Optional[str] = None,
    subscription_tier: Optional[str] = None,
    sort_by: Optional[str] = "created_at",
    sort_order: Optional[str] = "desc",
    page: int = 1,
    limit: int = 20,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """
    Get all users (Admin only) with advanced filtering, sorting, and pagination.
    """
    from sqlalchemy import or_
    
        
    query = db.query(User)
    
    if search:
        query = query.filter(
            or_(
                User.name.ilike(f"%{search}%"),
                User.email.ilike(f"%{search}%")
            )
        )
        
    if user_type and user_type != "all":
        query = query.filter(User.user_type == user_type)
        
    if role == "staff":
        query = query.filter(User.role.in_([UserRole(r) for r in STAFF_ROLES]))
    elif role and role != "all":
        query = query.filter(User.role == role)
        
    if subscription_tier and subscription_tier != "all":
        query = query.filter(User.subscription_tier == subscription_tier)
        
    # Sorting
    order_col = User.created_at
    if sort_by == 'name':
        order_col = User.name
    elif sort_by == 'email':
        order_col = User.email
    elif sort_by == 'user_type':
        order_col = User.user_type
    elif sort_by == 'role':
        order_col = User.role
    elif sort_by == 'subscription_tier':
        order_col = User.subscription_tier
        
    if sort_order == 'asc':
        query = query.order_by(order_col.asc())
    else:
        query = query.order_by(order_col.desc())
        
    total = query.count()
    users = query.offset((page - 1) * limit).limit(limit).all()
    
    return {
        "users": [account_summary(u) for u in users],
        "total": total,
        "page": page,
        "limit": limit,
        "has_more": total > (page * limit)
    }


class SubscriptionUpdate(BaseModel):
    subscription_tier: Optional[str] = None  # FREE, DAY_PASS, STARTER, PROFESSIONAL, AGENCY
    subscription_status: Optional[str] = None  # ACTIVE, INACTIVE, CANCELLED, EXPIRED


@app.put("/api/admin/users/{user_id}/subscription", dependencies=[Depends(require_area("money"))])
def update_user_subscription(
    user_id: str,
    update: SubscriptionUpdate,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """
    Update user subscription (Admin only).
    Use this to manually upgrade users who paid but weren't upgraded.
    """
    
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User not found"
        )
    
    # Update subscription tier
    if update.subscription_tier:
        try:
            tier = SubscriptionTier(update.subscription_tier.lower())
            user.subscription_tier = tier
        except ValueError:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Invalid tier. Must be one of: {[t.value for t in SubscriptionTier]}"
            )
    
    # Update subscription status
    if update.subscription_status:
        try:
            status_val = SubscriptionStatus(update.subscription_status.lower())
            user.subscription_status = status_val
        except ValueError:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Invalid status. Must be one of: {[s.value for s in SubscriptionStatus]}"
            )
    
    # For Day Pass, set trial_ends_at to 24 hours from now
    if update.subscription_tier and update.subscription_tier.lower() == "day_pass":
        user.trial_ends_at = datetime.utcnow() + timedelta(hours=24)
    
    db.commit()
    db.refresh(user)
    
    return {
        "message": "Subscription updated successfully",
        "user_id": user.id,
        "email": user.email,
        "subscription_tier": user.subscription_tier.value if user.subscription_tier else None,
        "subscription_status": user.subscription_status.value if user.subscription_status else None,
        "trial_ends_at": user.trial_ends_at.isoformat() if user.trial_ends_at else None
    }


@app.get("/api/admin/users/{user_id}/transactions", dependencies=[Depends(require_area("money"))])
def get_admin_user_transactions(
    user_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """
    Get all transactions for a specific user (Admin only).
    """
    
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User not found"
        )
    
    transactions = db.query(Transaction).filter(Transaction.user_id == user_id).order_by(Transaction.created_at.desc()).all()
    
    return {
        "user": {
            "id": user.id,
            "email": user.email,
            "name": user.name,
            "subscription_tier": user.subscription_tier.value if user.subscription_tier else None,
            "subscription_status": user.subscription_status.value if user.subscription_status else None,
        },
        "transactions": [
            {
                "id": t.id,
                "amount": t.amount,
                "currency": t.currency,
                "status": t.status.value if t.status else None,
                "payment_reference": t.reference,
                "plan_id": t.plan_id,
                "created_at": t.created_at.isoformat() if t.created_at else None,
            }
            for t in transactions
        ]
    }


# ============================================================================
# LEGACY ENDPOINTS (Backward Compatibility)
# ============================================================================

@app.get("/api/content", dependencies=[Depends(require_area("keys"))])
def get_content_legacy(admin: User = Depends(get_current_user)):
    """
    Legacy endpoint - returns Google Sheets data.
    """
    handler = SheetsHandler()
    data = handler.get_all_content()
    return data

# ============================================================================
# ADMIN STATISTICS ENDPOINTS
# ============================================================================

@app.get("/api/admin/stats", dependencies=[Depends(require_area("overview"))])
def get_admin_stats(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    
    # Financial Stats
    total_revenue_amount = db.query(func.sum(Transaction.amount)).filter(Transaction.status == PaymentStatus.SUCCESS).scalar() or 0
    active_subscriptions = db.query(User).filter(User.subscription_status == SubscriptionStatus.ACTIVE).count()
    pending_transactions = db.query(Transaction).filter(Transaction.status == PaymentStatus.PENDING).count()
    
    # Usage Stats
    total_users = db.query(User).count()
    total_brands = db.query(Brand).count()
    total_trends = db.query(Trend).count()
    total_content = db.query(Content).count()
    
    # Recent Transactions (Mix of Subscriptions and Wallet Transactions)
    recent_subscription_txs = db.query(Transaction).join(User).order_by(Transaction.created_at.desc()).limit(10).all()
    
    # Eager load relationships to avoid N+1 queries
    recent_wallet_txs = db.query(WalletTransaction).options(
        joinedload(WalletTransaction.from_wallet).joinedload(Wallet.user),
        joinedload(WalletTransaction.to_wallet).joinedload(Wallet.user)
    ).order_by(WalletTransaction.created_at.desc()).limit(10).all()

    combined_txs = []
    
    # Process subscription transactions
    for tx in recent_subscription_txs:
        combined_txs.append({
            "id": str(tx.id),
            "created_at": tx.created_at,
            "user_email": tx.user.email,
            "amount": tx.amount,
            "currency": tx.currency,
            "status": tx.status.value if tx.status else "unknown",
            "type": "SUBSCRIPTION"
        })

    # Process wallet transactions
    for tx in recent_wallet_txs:
        # Determine user email from wallet relationship
        user_email = "Unknown"
        if tx.from_wallet and tx.from_wallet.user:
            user_email = tx.from_wallet.user.email
        elif tx.to_wallet and tx.to_wallet.user:
            user_email = tx.to_wallet.user.email
            
        # Amount in cents to main currency unit if needed, assuming admin dashboard expects main unit
        # However, subscription amounts seem to be stored in main unit or cents? 
        # Usually stripe amounts are cents but let's assume consistency is needed.
        # Checking existing code: Transaction.amount doesn't seem to be divided.
        # WalletTransaction.amount is definitely cents.
        
        # NOTE: Adjust logic based on how frontend displays it. 
        # Frontend shows "currency amount".
        
        combined_txs.append({
            "id": str(tx.id),
            "created_at": tx.created_at,
            "user_email": user_email,
            "amount": tx.amount / 100, # Convert cents to unit for display consistency
            "currency": "KES", # Wallet is KES
            "status": tx.status.value if tx.status else "unknown",
            "type": tx.transaction_type.value if tx.transaction_type else "WALLET"
        })

    # Sort by date descending
    combined_txs.sort(key=lambda x: x["created_at"], reverse=True)
    
    # Take top 10
    recent_transactions_data = combined_txs[:10]

    # Model Overview Counts
    try:
        from database.marketplace_models import Campaign, Package, Bid, Dispute
        total_campaigns = db.query(Campaign).count()
        total_packages = db.query(Package).count()
        total_bids = db.query(Bid).count()
        total_disputes = db.query(Dispute).count()
    except:
        total_campaigns = total_packages = total_bids = total_disputes = 0

    try:
        from database.affiliate_models import Product, Order, BrandProfile, AffiliateLink
        total_products = db.query(Product).count()
        total_orders = db.query(Order).count()
        total_brand_profiles = db.query(BrandProfile).count()
        total_affiliate_links = db.query(AffiliateLink).count()
    except:
        total_products = total_orders = total_brand_profiles = total_affiliate_links = 0

    try:
        from database.tumanasi_models import TumansiRider
        total_riders = db.query(TumansiRider).count()
    except:
        total_riders = 0
        
    model_counts = {
        "Users": total_users,
        "Brands": total_brands,
        "Content": total_content,
        "Trends": total_trends,
        "Transactions": db.query(Transaction).count(),
        "Wallet Transactions": db.query(WalletTransaction).count(),
        "Influencer Profiles": db.query(InfluencerProfile).count(),
        "Packages": total_packages,
        "Campaigns": total_campaigns,
        "Bids": total_bids,
        "Disputes": total_disputes,
        "Products": total_products,
        "Orders": total_orders,
        "Brand Profiles": total_brand_profiles,
        "Affiliate Links": total_affiliate_links,
        "Logistics Riders": total_riders,
        "Generation Failures": db.query(GenerationFailure).count(),
        "External Services": db.query(ExternalService).count()
    }

    if not can(current_user, "money"):
        total_revenue_amount, recent_transactions_data = None, []
        for label in ("Transactions", "Wallets", "Wallet Transactions"):
            model_counts.pop(label, None)
    if not can(current_user, "keys"):
        model_counts.pop("External Services", None)

    return {
        "revenue": {
            "total": total_revenue_amount,
            "active_subscriptions": active_subscriptions
        },
        "users": {
            "total": total_users,
            "brands": total_brands,
            "influencers": db.query(InfluencerProfile).count()
        },
        "content": total_content,
        "recent_transactions": recent_transactions_data,
        "model_counts": model_counts
    }

@app.get("/api/admin/orders", dependencies=[Depends(require_area("money"))])
def get_admin_orders(
    page: int = Query(1, ge=1),
    limit: int = Query(20, ge=1, le=100),
    status_filter: Optional[str] = None,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    
    query = db.query(Transaction).join(User)
    
    # Filter by status if provided (success, pending, failed)
    if status_filter:
        try:
            status_enum = PaymentStatus(status_filter.lower())
            query = query.filter(Transaction.status == status_enum)
        except ValueError:
            pass # Ignore invalid status
            
    total = query.count()
    
    offset = (page - 1) * limit
    transactions = query.order_by(Transaction.created_at.desc()).offset(offset).limit(limit).all()
    
    return {
        "orders": [
            {
                "id": t.id,
                "created_at": t.created_at,
                "amount": t.amount,
                "currency": t.currency,
                "status": t.status.value if t.status else None,
                "payment_reference": t.reference,
                "plan_id": t.plan_id,
                "user_email": t.user.email,
                "user_name": t.user.name
            }
            for t in transactions
        ],
        "total": total,
        "page": page,
        "limit": limit,
        "total_pages": (total + limit - 1) // limit
    }

@app.get("/api/admin/latest", dependencies=[Depends(require_area("overview"))])
def get_admin_latest(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
        
    latest_users = db.query(User).order_by(User.created_at.desc()).limit(5).all()
    latest_brands = db.query(Brand).order_by(Brand.created_at.desc()).limit(5).all()
    latest_trends = db.query(Trend).order_by(Trend.timestamp.desc()).limit(5).all()
    latest_content = db.query(Content).order_by(Content.generated_at.desc()).limit(5).all()
    
    return {
        "users": [account_summary(u) for u in latest_users],
        "brands": latest_brands,
        "trends": latest_trends,
        "content": latest_content
    }

@app.get("/api/admin/brands", dependencies=[Depends(require_area("users"))])
def get_all_brands_admin(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
        
    # Join Brand with User to get owner details
    brands = db.query(Brand).join(User).all()
    from database.affiliate_models import BrandProfile, Product
    profiles = {p.brand_id: p for p in db.query(BrandProfile).all()}
    live = dict(db.query(Product.brand_profile_id, func.count(Product.id))
                .filter(Product.status == "active").group_by(Product.brand_profile_id).all())
    
    result = []
    for brand in brands:
        result.append({
            "id": brand.id,
            "name": brand.name,
            "industry": brand.industry,
            "created_at": brand.created_at,
            "is_active": brand.is_active,
            "owner": {
                "id": brand.user.id,
                "name": brand.user.name,
                "email": brand.user.email
            },
            "shop": {
                "id": profiles[brand.id].id,
                "products": live.get(profiles[brand.id].id, 0),
                "whatsapp_number": profiles[brand.id].whatsapp_number,
                "location": profiles[brand.id].business_location,
            } if brand.id in profiles else None,
        })
        
    # Shops first, the busiest at the top.
    result.sort(key=lambda b: (b["shop"] is None, -(b["shop"] or {}).get("products", 0), b["name"].lower()))
    return result

@app.get("/api/admin/users/{user_id}", dependencies=[Depends(require_area("users"))])
def get_admin_user_details(
    user_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
        
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    
    # Manually construct response
    return {
        "id": user.id,
        "name": user.name,
        "email": user.email,
        "role": user.role,
        "subscription_tier": user.subscription_tier,
        "subscription_status": user.subscription_status,
        "created_at": user.created_at,
        "brands": [
            {
                "id": b.id,
                "name": b.name,
                "industry": b.industry,
                "is_active": b.is_active,
                "created_at": b.created_at
            } for b in user.brands
        ],
        "usage": [
            {
                "month": u.month,
                "content_generated_count": u.content_generated_count,
                "api_calls_count": u.api_calls_count
            } for u in user.usage
        ]
    }

class RoleUpdate(BaseModel):
    role: str


@app.put("/api/admin/users/{user_id}/role", dependencies=[Depends(require_area("team"))])
def set_user_role(
    user_id: str,
    update: RoleUpdate,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Put someone on the team, change what they look after, or take them off. Owners only."""
    if update.role not in STAFF_ROLES + ("user",):
        raise HTTPException(status_code=400, detail="Role must be user, operations, finance or admin")
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    if user.id == current_user.id:
        # also means there is always at least one owner left
        raise HTTPException(status_code=400, detail="Ask another owner to change your own role")
    before = role_of(user)
    user.role = UserRole(update.role)
    db.commit()
    logger.warning(f"Role change: user {user.id} from {before} to {update.role} by {current_user.id}")
    return {"id": user.id, "role": update.role}


@app.delete("/api/admin/users/{user_id}", dependencies=[Depends(require_area("users.manage"))])
def delete_admin_user(
    user_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
        
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    if user.id == current_user.id:
        raise HTTPException(status_code=400, detail="You cannot delete your own account")
    if is_staff(user) and not can(current_user, "team"):
        raise HTTPException(status_code=403, detail="Only an owner can remove a staff account")
        
    # User's relationships defined with cascade="all, delete-orphan" will be deleted
    # Verify/Delete manual dependent records from additional modules that are not direct SQLAlchemy relationships on the User model
    
    # 1. Affiliate profiles and entities (if affiliate models use the same session/DB structure)
    try:
        from database.affiliate_models import BrandProfile, AffiliateProfile
        db.query(BrandProfile).filter(BrandProfile.user_id == user_id).delete()
        db.query(AffiliateProfile).filter(AffiliateProfile.user_id == user_id).delete()
    except ImportError:
        pass
        
    # 2. Delete the user
    db.delete(user)
    db.commit()
    
    return {"message": "User deleted successfully", "id": user_id}

@app.get("/api/admin/failures", dependencies=[Depends(require_area("marketplace"))])
def get_generation_failures(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """
    Get generation failures (Admin only).
    """
        
    failures = db.query(GenerationFailure).order_by(GenerationFailure.timestamp.desc()).limit(100).all()
    return failures

@app.get("/api/admin/content", dependencies=[Depends(require_area("marketplace"))])
def get_all_content_admin(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """
    Get all content items (Admin only).
    """
        
    content = db.query(Content).order_by(Content.generated_at.desc()).limit(100).all()
    return content

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)
