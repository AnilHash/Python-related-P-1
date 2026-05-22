# =============================================================================
# TIER 1 — FASTAPI REFERENCE
# All 16 patterns from Tier 1 TypeScript/Express, translated to Python + FastAPI
# Every pattern includes inline comments explaining the FastAPI-specific decision
#
# Install dependencies:
# pip install fastapi uvicorn[standard] pydantic[email] python-jose[cryptography]
#             passlib[bcrypt] sqlalchemy asyncpg python-dotenv pydantic-settings
#             python-multipart bleach boto3 structlog
# =============================================================================


# =============================================================================
# SESSION 1 — ROUTE SETUP & HANDLER STRUCTURE
# =============================================================================

# ── main.py ──────────────────────────────────────────────────────────────────

from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.responses import JSONResponse

from app.routers import users, auth
from app.middleware.request_id import RequestIDMiddleware
from app.middleware.logger import LoggerMiddleware
from app.core.database import init_db, close_db
from app.core.errors import AppError, app_error_handler, generic_error_handler


# lifespan = startup + shutdown combined — replaces separate on_event handlers
# Equivalent of verifyDbConnection() before server.listen() in Express
@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup — runs before first request
    await init_db()
    yield
    # Shutdown — runs after last request (SIGTERM/SIGINT)
    await close_db()


# FastAPI() = express() — app instance is the root
app = FastAPI(
    title="API",
    lifespan=lifespan,
    # Disable default exception handlers — we register our own below
    # Same as not using gin.Default() in Gin
)

# Global middleware — order is REVERSED in FastAPI vs Express
# FastAPI processes middleware bottom-up on request, top-down on response
# Register in reverse order of intended execution:
app.add_middleware(LoggerMiddleware)    # 2nd to run on request
app.add_middleware(RequestIDMiddleware) # 1st to run on request

# Exception handlers — FastAPI equivalent of globalErrorHandler
# Registered on app, not as middleware — cleaner than Express 4-arg pattern
app.add_exception_handler(AppError, app_error_handler)
app.add_exception_handler(Exception, generic_error_handler)

# Mount routers at prefix — same as app.use('/api/v1/users', userRoutes)
app.include_router(users.router, prefix="/api/v1/users", tags=["users"])
app.include_router(auth.router,  prefix="/api/v1/auth",  tags=["auth"])


# ── routers/users.py ─────────────────────────────────────────────────────────

from fastapi import APIRouter, Depends, status
from app.schemas.user import CreateUserSchema, UpdateUserSchema, UserResponse
from app.services.user_service import UserService
from app.dependencies import get_current_user, get_user_service
from app.core.errors import AppError

# APIRouter = express Router() — mounts under prefix set in main.py
router = APIRouter()


# Route decorator + async function = handler
# FastAPI injects dependencies automatically via Depends()
# No explicit req/res/next — FastAPI handles HTTP translation
@router.get("/{user_id}", response_model=UserResponse)
async def get_user(
    user_id: str,                                    # path param — auto-extracted
    current_user=Depends(get_current_user),          # = authenticate middleware
    service: UserService = Depends(get_user_service) # = dependency injection
):
    user = await service.find_by_id(user_id)
    if not user:
        raise AppError("NOT_FOUND", "User not found", 404)  # raise = throw in TS
    return user  # FastAPI serialises via response_model — no res.json() needed


@router.post("/", response_model=UserResponse, status_code=status.HTTP_201_CREATED)
async def create_user(
    body: CreateUserSchema,                          # = validate(createUserSchema)
    current_user=Depends(get_current_user),          # Depends = middleware chain
    service: UserService = Depends(get_user_service)
):
    # No try/catch needed at handler level —
    # exception handlers on app catch everything that raises
    user = await service.create(body)
    return user


@router.patch("/{user_id}", response_model=UserResponse)
async def update_user(
    user_id: str,
    body: UpdateUserSchema,
    current_user=Depends(get_current_user),
    service: UserService = Depends(get_user_service)
):
    updated = await service.update(user_id, body)
    return updated


@router.delete("/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_user(
    user_id: str,
    current_user=Depends(get_current_user),
    service: UserService = Depends(get_user_service)
):
    await service.delete(user_id)
    # No return needed for 204 — FastAPI sends empty body automatically


# =============================================================================
# SESSION 2 — MIDDLEWARE CHAINING
# =============================================================================

# ── middleware/request_id.py ──────────────────────────────────────────────────

import uuid
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response


# BaseHTTPMiddleware = Express middleware function
# dispatch() wraps the entire request/response cycle
# call_next(request) = next() — passes to next middleware or handler
class RequestIDMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next) -> Response:
        # Honour client-supplied ID — same rule as Express/Gin
        request_id = request.headers.get("x-request-id") or str(uuid.uuid4())

        # request.state = req context store — equivalent of c.Set() in Gin
        # Starlette request.state persists for the lifetime of the request
        request.state.request_id = request_id

        response = await call_next(request)  # run handler

        # Echo back — client can correlate request to logs
        response.headers["x-request-id"] = request_id
        return response


# ── middleware/logger.py ──────────────────────────────────────────────────────

import time
import structlog
from starlette.middleware.base import BaseHTTPMiddleware

log = structlog.get_logger()


class LoggerMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next) -> Response:
        start = time.time()

        response = await call_next(request)  # run handler first, log after

        # Post-response logging — same as res.on('finish') in Express
        duration_ms = round((time.time() - start) * 1000)
        status      = response.status_code

        level = "error" if status >= 500 else "warn" if status >= 400 else "info"
        getattr(log, level)(
            "request_completed",
            request_id  = getattr(request.state, "request_id", ""),
            method      = request.method,
            path        = request.url.path,
            status_code = status,
            duration_ms = duration_ms,
            user_id     = getattr(request.state, "user_id", "unauthenticated"),
        )

        return response


# ── dependencies.py — auth dependency ────────────────────────────────────────
# FastAPI dependencies replace route-level middleware
# Depends(get_current_user) = app.use(authenticate) per route

from fastapi import Depends, HTTPException
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from app.core.jwt import verify_access_token
from app.core.errors import AppError

security = HTTPBearer()  # auto-reads Authorization: Bearer <token> header


async def get_current_user(
    credentials: HTTPAuthorizationCredentials = Depends(security)
):
    # HTTPBearer returns 403 if header missing — override to 401
    # by making credentials optional and checking manually if needed
    payload = verify_access_token(credentials.credentials)
    # verify_access_token raises AppError on failure — bubbles to handler
    return payload


def require_role(role: str):
    """Factory dependency — same as requireRole(role) in TypeScript"""
    async def _check(current_user=Depends(get_current_user)):
        if current_user.role != role:
            raise AppError("FORBIDDEN", "Insufficient permissions", 403)
        return current_user
    return _check

# Usage: current_user=Depends(require_role("admin"))


# =============================================================================
# SESSION 3 — REQUEST VALIDATION & EARLY RETURN
# =============================================================================

# ── schemas/user.py ───────────────────────────────────────────────────────────
# Pydantic models = Zod schemas — single source of truth for shape + types
# FastAPI runs validation automatically when model used as body param

from pydantic import BaseModel, EmailStr, Field, model_validator
from typing import Optional, Literal
import re


class CreateUserSchema(BaseModel):
    email:    EmailStr                          # = z.string().email()
    password: str = Field(min_length=8, max_length=72)  # bcrypt truncates at 72
    name:     str = Field(min_length=1)
    role:     Literal["admin", "user"] = "user"  # = z.enum(['admin','user'])

    # Pydantic validators run at parse time — = Zod .transform()
    @classmethod
    def model_validator(cls, v):
        return v

    # Normalise email on ingest — = zEmail with .toLowerCase().trim()
    from pydantic import field_validator

    @field_validator("email")
    @classmethod
    def normalise_email(cls, v: str) -> str:
        return v.lower().strip()

    @field_validator("name")
    @classmethod
    def strip_name(cls, v: str) -> str:
        return v.strip()


class UpdateUserSchema(BaseModel):
    email: Optional[EmailStr] = None
    name:  Optional[str]      = Field(None, min_length=1)
    role:  Optional[Literal["admin", "user"]] = None

    # .refine() equivalent — at least one field must be present
    # model_validator runs after all field validators
    @model_validator(mode="after")
    def at_least_one_field(self):
        if not any([self.email, self.name, self.role]):
            raise ValueError("At least one field required")
        return self


class UserResponse(BaseModel):
    id:    str
    email: str
    role:  str

    # orm_mode / from_attributes lets Pydantic read SQLAlchemy ORM objects
    # Without this, model_validate(db_object) fails
    model_config = {"from_attributes": True}


# Query param validation — FastAPI injects typed query params directly
from fastapi import Query

@router.get("/")
async def list_users(
    # Query() = z.coerce.number().min(1).default(1) — FastAPI coerces string→int
    page:  int = Query(default=1,  ge=1),
    limit: int = Query(default=20, ge=1, le=100),
    role:  Optional[Literal["admin", "user"]] = None,
):
    ...


# Early return pattern — identical shape to TypeScript
async def get_user_handler(user_id: str, service: UserService):
    # Guard → raise, happy path last — same reading order as TS
    if not user_id:
        raise AppError("MISSING_ID", "id is required", 400)

    user = await service.find_by_id(user_id)
    if not user:
        raise AppError("NOT_FOUND", "User not found", 404)

    return user  # happy path — only reachable if all guards passed


# =============================================================================
# SESSION 4 — ERROR RESPONSE SHAPING
# =============================================================================

# ── core/errors.py ────────────────────────────────────────────────────────────

from fastapi import Request
from fastapi.responses import JSONResponse
from fastapi.exceptions import RequestValidationError


# AppError — typed exception, same role as AppError class in TypeScript
# Raise this anywhere in the stack — exception handlers catch and shape it
class AppError(Exception):
    def __init__(self, code: str, message: str, status_code: int,
                 details: list = None, cause: Exception = None):
        self.code        = code
        self.message     = message
        self.status_code = status_code
        self.details     = details
        self.cause       = cause  # original error — for logging, never sent to client
        super().__init__(message)


# Sentinel factories — same as Errors.notFound() in TypeScript
class Errors:
    @staticmethod
    def not_found(resource: str) -> AppError:
        return AppError("NOT_FOUND", f"{resource} not found", 404)

    @staticmethod
    def unauthorized() -> AppError:
        return AppError("UNAUTHORIZED", "Authentication required", 401)

    @staticmethod
    def forbidden() -> AppError:
        return AppError("FORBIDDEN", "Insufficient permissions", 403)

    @staticmethod
    def conflict(resource: str) -> AppError:
        return AppError("CONFLICT", f"{resource} already exists", 409)

    @staticmethod
    def internal() -> AppError:
        return AppError("INTERNAL_ERROR", "Something went wrong", 500)

    @staticmethod
    def rate_limited(retry_after: int) -> AppError:
        return AppError("RATE_LIMITED", "Too many requests", 429,
                        details=[{"retryAfter": retry_after}])


# app_error_handler — registered on app, handles all AppError raises
# = instanceof AppError branch in Express globalErrorHandler
async def app_error_handler(request: Request, exc: AppError) -> JSONResponse:
    body = {
        "error": {
            "code":       exc.code,
            "message":    exc.message,
            "requestId":  getattr(request.state, "request_id", ""),
        }
    }
    if exc.details:
        body["error"]["details"] = exc.details

    return JSONResponse(status_code=exc.status_code, content=body)


# Pydantic validation errors — = ZodError branch in Express globalErrorHandler
# FastAPI raises RequestValidationError when body fails Pydantic schema
async def validation_error_handler(request: Request, exc: RequestValidationError):
    details = [
        {"field": ".".join(str(l) for l in e["loc"]), "message": e["msg"]}
        for e in exc.errors()
    ]
    return JSONResponse(
        status_code=422,
        content={
            "error": {
                "code":      "VALIDATION_ERROR",
                "message":   "Invalid request data",
                "requestId": getattr(request.state, "request_id", ""),
                "details":   details,
            }
        }
    )


# Unknown error handler — = unknown Error branch in Express globalErrorHandler
async def generic_error_handler(request: Request, exc: Exception) -> JSONResponse:
    import logging
    logging.error(f"Unhandled error: {exc}", exc_info=True)
    # Never leak internal details — same rule as TypeScript
    return JSONResponse(
        status_code=500,
        content={
            "error": {
                "code":      "INTERNAL_ERROR",
                "message":   "Something went wrong",
                "requestId": getattr(request.state, "request_id", ""),
            }
        }
    )

# Register all handlers in main.py:
# app.add_exception_handler(AppError, app_error_handler)
# app.add_exception_handler(RequestValidationError, validation_error_handler)
# app.add_exception_handler(Exception, generic_error_handler)


# HTTP status code map — identical to TypeScript reference
# 400 Bad Request       → malformed input, failed validation
# 401 Unauthorized      → not authenticated
# 403 Forbidden         → authenticated but not permitted
# 404 Not Found         → resource doesn't exist
# 409 Conflict          → duplicate, already exists
# 422 Unprocessable     → valid shape, invalid semantics (Pydantic default for validation)
# 429 Too Many Requests → rate limited
# 500 Internal Server   → unexpected crash


# =============================================================================
# SESSION 5 — ENVIRONMENT VARIABLE CONFIG PATTERN
# =============================================================================

# ── core/config.py ───────────────────────────────────────────────────────────
# pydantic-settings = Zod configSchema — parses + validates env vars at startup
# Install: pip install pydantic-settings

from pydantic_settings import BaseSettings
from pydantic import field_validator
from functools import lru_cache
from typing import Literal


class Settings(BaseSettings):
    # Server
    node_env: Literal["development", "test", "production"] = "development"
    port:     int = 3000

    # Database
    db_host:     str
    db_port:     int = 5432
    db_name:     str
    db_user:     str
    db_password: str
    db_pool_min: int = 2
    db_pool_max: int = 10

    # Auth — enforce minimum lengths same as Zod .min(32)
    jwt_secret:            str
    jwt_expires_in:        str = "15m"
    refresh_token_secret:  str

    # AWS
    aws_region:    str = "us-east-1"
    aws_s3_bucket: str = ""

    # Logging
    log_level:    str = "info"
    service_name: str = "api"

    @field_validator("jwt_secret", "refresh_token_secret")
    @classmethod
    def validate_secret_length(cls, v: str, info) -> str:
        if len(v) < 32:
            raise ValueError(f"{info.field_name} must be at least 32 characters")
        return v

    # pydantic-settings reads from .env file automatically
    # No dotenv.config() call needed — = require('dotenv').config()
    model_config = {
        "env_file": ".env",
        "env_file_encoding": "utf-8",
        "case_sensitive": False,  # DB_HOST and db_host both work
    }

    # Derived properties — = isDev / isProd in TypeScript
    @property
    def is_dev(self) -> bool:
        return self.node_env == "development"

    @property
    def is_prod(self) -> bool:
        return self.node_env == "production"

    @property
    def is_test(self) -> bool:
        return self.node_env == "test"


# lru_cache = singleton — Settings() is only created once, reused everywhere
# Same as exporting const config = parsed.data in TypeScript
@lru_cache
def get_settings() -> Settings:
    return Settings()

# Usage everywhere:
# from app.core.config import get_settings
# settings = get_settings()
# settings.jwt_secret


# =============================================================================
# SESSION 6 — JWT ISSUE & VERIFY
# =============================================================================

# ── core/jwt.py ──────────────────────────────────────────────────────────────

from datetime import datetime, timedelta, timezone
from dataclasses import dataclass
from jose import jwt, JWTError, ExpiredSignatureError
from app.core.config import get_settings
from app.core.errors import AppError

settings = get_settings()


@dataclass
class TokenPayload:
    sub:   str   # userId — standard JWT claim
    role:  str
    email: str


@dataclass
class AuthTokens:
    access_token:  str
    refresh_token: str


def issue_tokens(payload: TokenPayload) -> AuthTokens:
    now = datetime.now(timezone.utc)

    # Access token — short-lived, full payload
    access_claims = {
        "sub":   payload.sub,
        "role":  payload.role,
        "email": payload.email,
        "exp":   now + timedelta(minutes=15),
        "iat":   now,
    }
    # jose.jwt.encode = jwt.sign() in jsonwebtoken
    # algorithm="HS256" = symmetric — same secret signs and verifies
    # Use "RS256" for multi-service (private key signs, public verifies)
    access_token = jwt.encode(access_claims, settings.jwt_secret, algorithm="HS256")

    # Refresh token — minimal payload, longer TTL
    refresh_claims = {
        "sub": payload.sub,
        "exp": now + timedelta(days=7),
        "iat": now,
    }
    refresh_token = jwt.encode(refresh_claims, settings.refresh_token_secret, algorithm="HS256")

    return AuthTokens(access_token=access_token, refresh_token=refresh_token)


def verify_access_token(token: str) -> TokenPayload:
    try:
        # jwt.decode = jwt.verify() in jsonwebtoken — raises on failure
        payload = jwt.decode(token, settings.jwt_secret, algorithms=["HS256"])
        return TokenPayload(
            sub=payload["sub"],
            role=payload["role"],
            email=payload["email"],
        )
    except ExpiredSignatureError:
        # Map to AppError — same as TokenExpiredError branch in TypeScript
        raise AppError("TOKEN_EXPIRED", "Token has expired", 401)
    except JWTError:
        raise AppError("TOKEN_INVALID", "Token is invalid", 401)


def verify_refresh_token(token: str) -> str:
    """Returns sub (userId) from valid refresh token"""
    try:
        payload = jwt.decode(token, settings.refresh_token_secret, algorithms=["HS256"])
        return payload["sub"]
    except ExpiredSignatureError:
        raise AppError("REFRESH_TOKEN_EXPIRED", "Refresh token has expired", 401)
    except JWTError:
        raise AppError("REFRESH_TOKEN_INVALID", "Refresh token is invalid", 401)


# ── routers/auth.py ───────────────────────────────────────────────────────────

from fastapi import APIRouter, Response
from pydantic import BaseModel, EmailStr
from app.core.jwt import issue_tokens, verify_refresh_token, TokenPayload
from app.services.user_service import UserService
from app.core.errors import Errors

router = APIRouter()


class LoginInput(BaseModel):
    email:    EmailStr
    password: str


@router.post("/login")
async def login(body: LoginInput, response: Response,
                service: UserService = Depends(get_user_service)):
    user = await service.verify_credentials(body.email, body.password)
    # verify_credentials raises Errors.unauthorized() if wrong — no enumeration

    tokens = issue_tokens(TokenPayload(sub=user.id, role=user.role, email=user.email))

    # Refresh token in httpOnly cookie — XSS proof, JS can't read it
    # Equivalent of res.cookie('refreshToken', ..., { httpOnly: true }) in Express
    response.set_cookie(
        key      = "refreshToken",
        value    = tokens.refresh_token,
        httponly = True,               # not accessible via document.cookie
        secure   = settings.is_prod,  # HTTPS only in production
        samesite = "strict",
        max_age  = 7 * 24 * 60 * 60,  # 7 days in seconds
    )

    # Access token in body — client stores in memory, not localStorage
    return {"data": {"accessToken": tokens.access_token}}


# =============================================================================
# SESSION 7 — PASSWORD HASHING & COMPARE
# =============================================================================

# ── core/password.py ─────────────────────────────────────────────────────────

from passlib.context import CryptContext

# CryptContext = bcrypt wrapper — same as bcrypt in Node.js
# schemes=["bcrypt"] locks the algorithm
# deprecated="auto" marks old hashes for rehashing on next login
pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")

BCRYPT_ROUNDS = 10  # cost factor — pull from settings in real services


def hash_password(plaintext: str) -> str:
    # hash() generates salt internally and embeds it — same as bcrypt.hash() in Node
    return pwd_context.hash(plaintext, rounds=BCRYPT_ROUNDS)


def compare_password(plaintext: str, hashed: str) -> bool:
    # verify() is timing-safe — same timing regardless of where mismatch occurs
    # Returns True if match, False if not — never raises on mismatch
    return pwd_context.verify(plaintext, hashed)


# ── services/user_service.py — credential verification ───────────────────────

from app.core.password import compare_password
from app.core.errors import Errors

DUMMY_HASH = "$2b$10$N9qo8uLOickgx2ZMRZoMyeIjZAgcfl7p92ldGxad68LJZdL17lhWy"


async def verify_credentials(email: str, password: str):
    user = await UserRepository.find_by_email(email)

    # Always run compare even if user not found — prevents timing attack
    hash_to_compare = user.password_hash if user else DUMMY_HASH
    valid = compare_password(password, hash_to_compare)

    # Reject after compare — never before — timing consistency
    if not user or not valid:
        raise Errors.unauthorized()  # same error for both — no email enumeration

    return user


# =============================================================================
# SESSION 8 — CONNECTION POOL SETUP
# =============================================================================

# ── core/database.py ─────────────────────────────────────────────────────────
# Using SQLAlchemy async + asyncpg (PostgreSQL)
# Install: pip install sqlalchemy asyncpg

from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession, async_sessionmaker
from sqlalchemy.orm import DeclarativeBase
from sqlalchemy import text
import logging
from app.core.config import get_settings

settings  = get_settings()
log       = logging.getLogger(__name__)

# Connection string — asyncpg driver for async support
# postgresql+asyncpg:// = async equivalent of postgresql:// in sync SQLAlchemy
DATABASE_URL = (
    f"postgresql+asyncpg://{settings.db_user}:{settings.db_password}"
    f"@{settings.db_host}:{settings.db_port}/{settings.db_name}"
)

# create_async_engine = knex() / sql.Open() — creates the pool, not a connection
# pool_size = DB_POOL_MAX, max_overflow = extra connections beyond pool_size
engine = create_async_engine(
    DATABASE_URL,
    pool_size        = settings.db_pool_max,  # max permanent connections
    max_overflow     = 5,                     # extra burst connections
    pool_pre_ping    = True,                  # validate connection before use
                                              # = afterCreate: conn.query('SELECT 1')
    pool_recycle     = 1800,                  # recycle connections every 30min
                                              # prevents stale handles after DB restart
    echo             = settings.is_dev,       # log SQL in dev — never in prod
)

# Session factory — creates AsyncSession objects per request
# autocommit=False: transactions must be committed explicitly
# expire_on_commit=False: objects remain usable after commit
AsyncSessionLocal = async_sessionmaker(
    engine,
    class_        = AsyncSession,
    autocommit    = False,
    expire_on_commit = False,
)


class Base(DeclarativeBase):
    pass


async def init_db() -> None:
    """Verify connectivity at startup — fail before accepting traffic"""
    async with engine.connect() as conn:
        await conn.execute(text("SELECT 1"))
    log.info("Database connection pool initialised")


async def close_db() -> None:
    """Release pool on shutdown — equivalent of db.destroy() in knex"""
    await engine.dispose()
    log.info("Database pool closed")


# FastAPI dependency — provides a DB session per request, auto-commits/rollbacks
# Equivalent of pool.connect() → release pattern in TypeScript
async def get_db() -> AsyncSession:
    async with AsyncSessionLocal() as session:
        try:
            yield session            # handler runs here with active session
            await session.commit()   # auto-commit if no exception raised
        except Exception:
            await session.rollback() # auto-rollback on any exception
            raise


# =============================================================================
# SESSION 9 — CRUD WITH FULL ERROR HANDLING
# =============================================================================

# ── repositories/user_repository.py ──────────────────────────────────────────

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, update, delete
from sqlalchemy.exc import IntegrityError
from app.models.user import UserModel
from app.core.errors import AppError
import re


def map_db_error(exc: Exception, context: str) -> AppError:
    """Maps SQLAlchemy/PostgreSQL errors to AppError — same as mapDbError() in TS"""
    if isinstance(exc, IntegrityError):
        orig = str(exc.orig)
        # Parse PG error code from SQLAlchemy IntegrityError message
        if "23505" in orig or "unique" in orig.lower():
            return AppError("CONFLICT", "Already exists", 409)
        if "23503" in orig or "foreign key" in orig.lower():
            return AppError("INVALID_REFERENCE", "Referenced resource does not exist", 400)
        if "23502" in orig or "not-null" in orig.lower():
            return AppError("MISSING_FIELD", "Required field missing", 400)

    import logging
    logging.error(f"DB error in {context}: {exc}")
    return AppError("DB_ERROR", "Database operation failed", 500)


class UserRepository:
    def __init__(self, db: AsyncSession):
        self.db = db  # session injected — same as db passed to knex queries

    async def find_by_id(self, user_id: str) -> UserModel | None:
        result = await self.db.execute(
            select(UserModel).where(UserModel.id == user_id)
        )
        return result.scalar_one_or_none()  # None if not found — never raises

    async def find_by_email(self, email: str) -> UserModel | None:
        result = await self.db.execute(
            select(UserModel).where(UserModel.email == email)
        )
        return result.scalar_one_or_none()

    async def create(self, email: str, password_hash: str, role: str = "user") -> UserModel:
        try:
            user = UserModel(email=email, password_hash=password_hash, role=role)
            self.db.add(user)
            await self.db.flush()  # write to DB within transaction, get back generated ID
                                   # equivalent of .returning('*') in knex
            await self.db.refresh(user)  # reload to get DB-generated fields
            return user
        except IntegrityError as e:
            raise map_db_error(e, "UserRepository.create")

    async def update(self, user_id: str, **kwargs) -> UserModel:
        try:
            result = await self.db.execute(
                update(UserModel)
                .where(UserModel.id == user_id)
                .values(**kwargs)
                .returning(UserModel)
            )
            user = result.scalar_one_or_none()

            # update().returning() — None means no row matched — 404
            if not user:
                raise AppError("NOT_FOUND", "User not found", 404)

            return user
        except AppError:
            raise  # re-raise AppErrors — don't double-wrap
        except IntegrityError as e:
            raise map_db_error(e, "UserRepository.update")

    async def delete(self, user_id: str) -> None:
        result = await self.db.execute(
            delete(UserModel).where(UserModel.id == user_id)
        )
        if result.rowcount == 0:
            # 0 rows affected = row didn't exist — same as TS
            raise AppError("NOT_FOUND", "User not found", 404)


# Repository dependency — provides UserRepository per request with session
async def get_user_repository(db: AsyncSession = Depends(get_db)) -> UserRepository:
    return UserRepository(db)


# =============================================================================
# SESSION 10 — INPUT SANITIZATION & SCHEMA VALIDATION
# =============================================================================

# ── core/sanitize.py ─────────────────────────────────────────────────────────
# bleach = Python's DOMPurify equivalent
# Install: pip install bleach

import bleach
from typing import Any


# strip all HTML — equivalent of DOMPurify with ALLOWED_TAGS: []
def sanitize_string(s: str) -> str:
    return bleach.clean(s, tags=[], strip=True)


def sanitize_dict(data: dict) -> dict:
    """Recursively sanitize all string values — same as sanitizeObject() in TS"""
    result = {}
    for key, value in data.items():
        if isinstance(value, str):
            result[key] = sanitize_string(value)
        elif isinstance(value, dict):
            result[key] = sanitize_dict(value)   # recurse into nested objects
        else:
            result[key] = value                   # numbers, bools pass through
    return result


# Pydantic validators handle most sanitization automatically:
# - EmailStr normalises email format
# - Field(min_length=1) catches empty strings
# - strip() in field_validator trims whitespace
# Use sanitize_string only for free-text fields (name, bio, description)

# ── middleware/sanitize.py — sanitize middleware ──────────────────────────────

from starlette.middleware.base import BaseHTTPMiddleware
import json


class SanitizeMiddleware(BaseHTTPMiddleware):
    """Sanitizes request body before it reaches route handlers"""
    async def dispatch(self, request: Request, call_next):
        # Only sanitize JSON bodies
        if request.headers.get("content-type", "").startswith("application/json"):
            try:
                body_bytes = await request.body()
                body       = json.loads(body_bytes)
                if isinstance(body, dict):
                    sanitized  = sanitize_dict(body)
                    # Replace body with sanitized version
                    import io
                    request._body = json.dumps(sanitized).encode()
            except Exception:
                pass  # let Pydantic handle malformed JSON

        return await call_next(request)


# SQL injection — SQLAlchemy parameterizes automatically, same as knex
# ❌ NEVER:  f"SELECT * FROM users WHERE email = '{email}'"
# ✅ ALWAYS: select(User).where(User.email == email)  — parameterized by ORM

# NoSQL injection (if using MongoDB via motor):
# ❌ NEVER:  collection.find_one({"email": request_body["email"]})
# ✅ ALWAYS: collection.find_one({"email": str(request_body["email"])})


# =============================================================================
# SESSION 11 — LAMBDA HANDLER STRUCTURE (Python FastAPI via Mangum)
# =============================================================================

# ── lambda_handler.py ─────────────────────────────────────────────────────────
# Mangum wraps FastAPI/ASGI app for Lambda — cleaner than raw Lambda handlers
# Install: pip install mangum

from mangum import Mangum
from app.main import app  # your FastAPI app

# Module-level — runs once per cold start
# Mangum handles event parsing, response formatting automatically
handler = Mangum(app, lifespan="off")
# lifespan="off" — Lambda manages process lifecycle, not Mangum
# If you need startup code, use @app.on_event("startup") or lifespan context

# ── Raw Lambda handler (without Mangum, for non-HTTP triggers) ────────────────

import json
import logging
import boto3
from app.core.config import get_settings
from app.core.database import init_db

log      = logging.getLogger(__name__)
settings = get_settings()

# Module-level init — runs once per cold start, reused across warm invocations
# Same pattern as TypeScript: expensive setup outside handler function
_db_initialised = False


async def _ensure_init():
    global _db_initialised
    if not _db_initialised:
        await init_db()
        _db_initialised = True


def lambda_handler(event: dict, context) -> dict:
    """
    Raw Lambda handler — use when not behind API Gateway
    context.aws_request_id = context.awsRequestId in TypeScript
    """
    import asyncio

    async def _handler():
        await _ensure_init()
        request_id = context.aws_request_id

        try:
            # event parsing — same rules as TypeScript
            body = {}
            if event.get("body"):
                body = json.loads(event["body"])  # always a string — parse manually

            path_params  = event.get("pathParameters") or {}
            query_params = event.get("queryStringParameters") or {}
            headers      = {k.lower(): v for k, v in (event.get("headers") or {}).items()}

            # Route on httpMethod
            method = event.get("httpMethod", "")
            user_id = path_params.get("id")

            if method == "GET" and user_id:
                from app.services.user_service import UserService
                user = await UserService.find_by_id(user_id)
                if not user:
                    return _response(404, {"error": {"code": "NOT_FOUND", "message": "User not found", "requestId": request_id}})
                return _response(200, {"data": user.dict()})

            return _response(405, {"error": {"code": "METHOD_NOT_ALLOWED"}})

        except Exception as e:
            log.error(f"Unhandled error: {e}", exc_info=True,
                      extra={"requestId": request_id})
            # Never leak internals — same as TypeScript
            return _response(500, {"error": {"code": "INTERNAL_ERROR", "message": "Something went wrong", "requestId": request_id}})

    return asyncio.run(_handler())


def _response(status: int, body: dict) -> dict:
    """Equivalent of ok/notFound/internal helpers in TypeScript Lambda"""
    return {
        "statusCode": status,
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(body),
    }


# =============================================================================
# SESSION 12 — API GATEWAY EVENT PARSING
# =============================================================================

# ── core/parse_event.py ───────────────────────────────────────────────────────

import base64
import json
from dataclasses import dataclass, field
from typing import Any


@dataclass
class ParsedEvent:
    method:       str
    path:         str
    path_params:  dict = field(default_factory=dict)
    query_params: dict = field(default_factory=dict)
    headers:      dict = field(default_factory=dict)  # normalised lowercase
    body:         Any  = None
    request_id:   str  = ""


def parse_api_gw_event(event: dict) -> ParsedEvent:
    """
    Normalise API Gateway event — same as parseEvent() in TypeScript
    Handles v1 (REST API) and v2 (HTTP API) shapes
    """
    # Detect v1 vs v2 — same logic as TypeScript isV2() check
    is_v2 = "requestContext" in event and "http" in event.get("requestContext", {})

    if is_v2:
        method     = event["requestContext"]["http"]["method"]
        path       = event["requestContext"]["http"]["path"]
        request_id = event["requestContext"]["requestId"]
    else:
        method     = event.get("httpMethod", "")
        path       = event.get("path", "")
        request_id = event.get("requestContext", {}).get("requestId", "")

    # Normalise headers to lowercase — HTTP headers are case-insensitive
    raw_headers = event.get("headers") or {}
    headers     = {k.lower(): v for k, v in raw_headers.items()}

    # Defensive None handling — same as ?? {} in TypeScript
    path_params  = event.get("pathParameters")        or {}
    query_params = event.get("queryStringParameters") or {}

    # Body — always a string or None — parse carefully
    body = None
    raw_body = event.get("body")
    if raw_body:
        # Base64 decode for binary payloads — same as isBase64Encoded check in TS
        if event.get("isBase64Encoded"):
            raw_body = base64.b64decode(raw_body).decode("utf-8")
        try:
            body = json.loads(raw_body)
        except json.JSONDecodeError:
            body = raw_body  # return as string if not JSON

    return ParsedEvent(
        method       = method,
        path         = path,
        path_params  = path_params,
        query_params = query_params,
        headers      = headers,
        body         = body,
        request_id   = request_id,
    )


def extract_bearer_token(event: ParsedEvent) -> str | None:
    """Extract Bearer token from normalised headers"""
    auth = event.headers.get("authorization", "")
    if not auth.startswith("Bearer "):
        return None
    return auth.removeprefix("Bearer ")


# =============================================================================
# SESSION 13 — ERROR WRAPPING & PROPAGATION
# =============================================================================

# ── core/wrap_error.py ────────────────────────────────────────────────────────

import logging
from app.core.errors import AppError

log = logging.getLogger(__name__)


def wrap_error(exc: Exception, context: str, app_error: AppError) -> AppError:
    """
    Wrap a third-party error into AppError — same as wrapError() in TypeScript
    Logs at the boundary — one log per error, at the source of truth
    """
    # Log full error at boundary — this is where you have context
    log.error(f"Error in {context}: {exc}", exc_info=True)

    # Preserve original as cause — for internal debugging, never sent to client
    app_error.cause = exc
    return app_error


# ── Usage — wrapping boto3 (AWS SDK) error ────────────────────────────────────

import boto3
from botocore.exceptions import ClientError
from app.core.wrap_error import wrap_error
from app.core.errors import AppError


class StorageService:
    def __init__(self):
        # Module-level SDK client — init once, reuse across invocations
        self.s3 = boto3.client("s3")

    async def upload_file(self, key: str, data: bytes, content_type: str) -> str:
        try:
            self.s3.put_object(
                Bucket      = settings.aws_s3_bucket,
                Key         = key,
                Body        = data,
                ContentType = content_type,
            )
            return f"s3://{settings.aws_s3_bucket}/{key}"
        except ClientError as e:
            # boto3 raises ClientError for all AWS errors — inspect error code
            error_code = e.response["Error"]["Code"]
            if error_code == "NoSuchBucket":
                raise wrap_error(e, "StorageService.upload_file",
                                 AppError("BUCKET_NOT_FOUND", "Storage bucket not found", 500))
            raise wrap_error(e, "StorageService.upload_file",
                             AppError("UPLOAD_FAILED", "File upload failed", 500))

    async def fetch_external(self, url: str):
        import httpx
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                response = await client.get(url)
                response.raise_for_status()
                return response.json()
        except httpx.TimeoutException as e:
            raise wrap_error(e, "StorageService.fetch_external",
                             AppError("EXTERNAL_TIMEOUT", "External API timed out", 504))
        except httpx.HTTPStatusError as e:
            if e.response.status_code == 404:
                raise wrap_error(e, "StorageService.fetch_external",
                                 AppError("EXTERNAL_NOT_FOUND", "Resource not found", 404))
            raise wrap_error(e, "StorageService.fetch_external",
                             AppError("EXTERNAL_ERROR", "External service error", 502))


# Re-raise pattern — check before wrapping to avoid double-wrap
# In Python: isinstance() replaces TypeScript instanceof
def safe_wrap(exc: Exception, context: str, app_error: AppError) -> AppError:
    if isinstance(exc, AppError):
        return exc  # already an AppError — pass through, don't double-wrap
    return wrap_error(exc, context, app_error)


# =============================================================================
# SESSION 14 — GLOBAL ERROR HANDLER
# =============================================================================

# ── Already covered in Session 4 (core/errors.py) ─────────────────────────────
# FastAPI's exception handler system is cleaner than Express 4-arg middleware
# No registration order issue — handlers are matched by exception type

# Full registration in main.py:
from fastapi.exceptions import RequestValidationError

app.add_exception_handler(AppError,                 app_error_handler)
app.add_exception_handler(RequestValidationError,   validation_error_handler)
app.add_exception_handler(Exception,                generic_error_handler)
# Order matters only when exception types overlap — more specific first

# 404 for unmatched routes — FastAPI equivalent of notFoundHandler
from fastapi import Request
from fastapi.responses import JSONResponse


@app.exception_handler(404)
async def not_found_handler(request: Request, exc) -> JSONResponse:
    return JSONResponse(
        status_code=404,
        content={
            "error": {
                "code":      "NOT_FOUND",
                "message":   f"Route {request.method} {request.url.path} not found",
                "requestId": getattr(request.state, "request_id", ""),
            }
        }
    )


# SyntaxError on malformed JSON — FastAPI handles automatically
# Returns 422 with message "JSON decode error" — override if needed:
@app.exception_handler(json.JSONDecodeError)
async def json_error_handler(request: Request, exc: json.JSONDecodeError):
    return JSONResponse(
        status_code=400,
        content={"error": {"code": "INVALID_JSON", "message": "Invalid JSON body",
                           "requestId": getattr(request.state, "request_id", "")}}
    )


# =============================================================================
# SESSION 15 — STRUCTURED LOG ENTRY
# =============================================================================

# ── core/logger.py — using structlog ────────────────────────────────────────
# structlog = Python's pino equivalent — structured JSON logging
# Install: pip install structlog

import logging
import structlog
import sys
from app.core.config import get_settings

settings = get_settings()


def configure_logging():
    """Call once at startup — before first log entry"""

    # Shared processors — run on every log entry
    shared_processors = [
        structlog.contextvars.merge_contextvars,       # thread request context
        structlog.stdlib.add_log_level,                # add "level" field
        structlog.stdlib.add_logger_name,              # add "logger" field
        structlog.processors.TimeStamper(fmt="iso"),   # ISO 8601 timestamp
        structlog.processors.StackInfoRenderer(),
    ]

    if settings.is_dev:
        # Pretty output for development — equivalent of pino-pretty
        processors = shared_processors + [
            structlog.dev.ConsoleRenderer()
        ]
    else:
        # JSON output for production — ingested by CloudWatch/Datadog
        processors = shared_processors + [
            structlog.processors.dict_tracebacks,
            structlog.processors.JSONRenderer(),
        ]

    structlog.configure(
        processors            = processors,
        wrapper_class         = structlog.make_filtering_bound_logger(
                                    logging.getLevelName(settings.log_level.upper())
                                ),
        context_class         = dict,
        logger_factory        = structlog.PrintLoggerFactory(sys.stdout),
        cache_logger_on_first_use = True,
    )


# Context-aware logger — reads from structlog contextvars
# structlog.contextvars = Python's equivalent of AsyncLocalStorage
log = structlog.get_logger()

# Bind request context — call in middleware, reads in any module automatically
# Equivalent of req.log = logger.child({ requestId, userId }) in pino
def bind_request_context(request_id: str, user_id: str = "unauthenticated",
                          method: str = "", path: str = "") -> None:
    structlog.contextvars.clear_contextvars()  # clear previous request's context
    structlog.contextvars.bind_contextvars(
        request_id = request_id,
        user_id    = user_id,
        service    = settings.service_name,
        method     = method,
        path       = path,
    )


# ── middleware/context_logger.py ──────────────────────────────────────────────

class ContextLoggerMiddleware(BaseHTTPMiddleware):
    """Binds request context into structlog — equivalent of requestLogger middleware"""
    async def dispatch(self, request: Request, call_next):
        bind_request_context(
            request_id = getattr(request.state, "request_id", ""),
            method     = request.method,
            path       = request.url.path,
        )
        return await call_next(request)


# Usage anywhere in the stack — no request object needed
# structlog reads bound context automatically — same as ALS in TypeScript

# log.info("user_created", user_id="u_123", action="user.created")
# log.warning("cache_miss", cache_key="user:u_123")
# log.error("db_error", error=str(exc), context="UserRepository.create")

# Log level rules — identical to TypeScript
# info    → normal business events: request handled, user created
# warning → unexpected but recoverable: cache miss, retry triggered
# error   → failure that affected a request: DB error, external timeout
# critical→ service cannot continue — always exit after


# =============================================================================
# SESSION 16 — REQUEST ID THREADING
# =============================================================================

# ── structlog contextvars = AsyncLocalStorage ─────────────────────────────────
# Python's structlog.contextvars is the exact equivalent of ALS in Node.js
# bind_contextvars() = als.run({ requestId }) — writes to async-local context
# All log calls in the same async task automatically include bound values
# No arg passing needed — same zero-boilerplate model as ALS

# ── middleware/request_context.py ─────────────────────────────────────────────

from starlette.middleware.base import BaseHTTPMiddleware
import structlog.contextvars as ctx


class RequestContextMiddleware(BaseHTTPMiddleware):
    """
    Full request context setup — combines requestId + logger binding
    Equivalent of requestId middleware + als.run() in TypeScript
    """
    async def dispatch(self, request: Request, call_next):
        request_id = getattr(request.state, "request_id", "unknown")

        # Bind context — all log calls in this request's async chain carry these
        ctx.clear_contextvars()
        ctx.bind_contextvars(
            request_id = request_id,
            method     = request.method,
            path       = request.url.path,
            service    = settings.service_name,
        )

        response = await call_next(request)

        # Clear context after request — prevents leaking into next request
        # ALS handles this automatically in Node — in Python we clear manually
        ctx.clear_contextvars()
        return response


# ── Updating context mid-request (after auth) ────────────────────────────────

async def get_current_user(credentials = Depends(security)):
    payload = verify_access_token(credentials.credentials)

    # Bind userId after auth — now available in all downstream logs
    # = setUserId(sub) into ALS in TypeScript
    ctx.bind_contextvars(user_id=payload.sub)

    return payload


# ── Usage in repository — no request object needed ───────────────────────────

class UserRepository:
    async def create(self, email: str, password_hash: str, role: str) -> UserModel:
        # log automatically includes request_id + user_id from contextvars
        log.info("creating_user", email=email)
        try:
            user = UserModel(email=email, password_hash=password_hash, role=role)
            self.db.add(user)
            await self.db.flush()
            log.info("user_created", user_id=str(user.id))
            return user
        except IntegrityError as e:
            log.error("user_create_failed", error=str(e))
            raise map_db_error(e, "UserRepository.create")


# ── Job worker context — same as job worker in TypeScript ────────────────────

async def process_job(job_id: str, payload: dict):
    # Workers create their own context — same pattern, different entry point
    ctx.clear_contextvars()
    ctx.bind_contextvars(
        request_id = f"job_{job_id}",
        job_id     = job_id,
        service    = settings.service_name,
    )

    log.info("job_started", payload=payload)
    # ... job logic — all log calls carry job_id automatically
    log.info("job_completed")
    ctx.clear_contextvars()


# =============================================================================
# END OF TIER 1 — FASTAPI REFERENCE
#
# Express/TypeScript → FastAPI translation summary:
#
#  Express / TypeScript              FastAPI / Python
#  ──────────────────────────────────────────────────────────────────
#  app.use(middleware)               app.add_middleware(MiddlewareClass)
#  router.get('/:id', handler)       @router.get("/{id}")
#  req.body                          body: Schema (Pydantic auto-injects)
#  req.params.id                     id: str (path param)
#  req.query.page                    page: int = Query(default=1)
#  req.headers['auth']               request.headers.get("authorization")
#  next()                            await call_next(request)
#  next(err)                         raise AppError(...)
#  res.status(200).json({})          return {} (FastAPI serialises)
#  res.status(204).send()            return (empty, status_code=204)
#  Depends(authenticate)             Depends(get_current_user)
#  Zod schema                        Pydantic BaseModel
#  z.coerce.number()                 int = Query() (auto-coerced)
#  process.env.JWT_SECRET            settings.jwt_secret (pydantic-settings)
#  AsyncLocalStorage                 structlog.contextvars
#  logger.child({ requestId })       ctx.bind_contextvars(request_id=...)
#  jwt.sign() / jwt.verify()         jwt.encode() / jwt.decode() (python-jose)
#  bcrypt.hash() / bcrypt.compare()  pwd_context.hash() / pwd_context.verify()
#  sql.DB (pg pool)                  create_async_engine (SQLAlchemy)
#  knex('table').where({ id })       select(Model).where(Model.id == id)
#  IntegrityError PG codes           IntegrityError + str(exc.orig)
#  instanceof AppError               isinstance(exc, AppError)
#  globalErrorHandler (4-arg)        app.add_exception_handler(Type, handler)
#  pino logger                       structlog
#  module-level init (Lambda)        module-level + _initialised flag
#  Mangum not needed                 from mangum import Mangum; handler = Mangum(app)
# =============================================================================
