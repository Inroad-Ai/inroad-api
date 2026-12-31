"""A file about the product, and the first look at its website. No goal in the
path: setup reads them before the founder has one, and nothing is saved."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, File, UploadFile
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import require_user_id
from app.core.rate_limit import limit_by_user
from app.core.rate_limit_policies import FOUNDER_SITE_CHECK_PER_USER, FOUNDER_WRITE_PER_USER
from app.db.session import get_db
from app.pipelines.founder_customers.schemas.facts import SiteLook
from app.pipelines.founder_customers.schemas.product_read import ProductFileRead, ProductReadStart
from app.pipelines.founder_customers.services import company_pages, product_files

router = APIRouter(prefix="/api/founder", tags=["founder"])


@router.post(
    "/product-file",
    response_model=ProductFileRead,
    dependencies=[Depends(limit_by_user(FOUNDER_WRITE_PER_USER))],
)
async def read_product_file(
    file: UploadFile = File(...),
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> ProductFileRead:
    # One byte past the limit is enough to refuse a file without holding all of it.
    data = await file.read(product_files.MAX_FILE_BYTES + 1)
    return await product_files.read_file(
        db,
        user_id=user_id,
        data=data,
        content_type=file.content_type or "",
        filename=file.filename,
    )


@router.post(
    "/site-look",
    response_model=SiteLook,
    dependencies=[Depends(limit_by_user(FOUNDER_SITE_CHECK_PER_USER))],
)
async def look_at_site(
    body: ProductReadStart, user_id: UUID = Depends(require_user_id)
) -> SiteLook:
    """The name, line and logo on the home page, in one plain request, so the
    founder sees their product while the full read runs."""
    return await company_pages.look(str(body.website))
