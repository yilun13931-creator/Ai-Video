"""Private Windows releases. Publishing is limited to the service owner."""
import os
from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Response
from pydantic import BaseModel, Field

def owner_only(authorization: Optional[str] = Header(None)):
    from desktop_access import owner_only as require_owner
    return require_owner(authorization)


router = APIRouter(prefix="/api/desktop/releases")
LATEST = "windows/stable.json"


class Package(BaseModel):
    version: str = Field(pattern=r"^[1-9][0-9]{0,3}\.[0-9]{1,4}\.[0-9]{1,4}$")
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    size: int = Field(gt=0, le=536870912)

    def key(self):
        return f"windows/{self.version}/{self.sha256}.zip"


def storage():
    # Do not affect the login or generation endpoints when storage is unavailable.
    import boto3
    from botocore.config import Config
    env = lambda key: os.environ["MV_RELEASE_" + key]
    return boto3.client(
        "s3", endpoint_url=env("ENDPOINT"), region_name=env("REGION"),
        aws_access_key_id=env("ACCESS_KEY_ID"), aws_secret_access_key=env("SECRET_ACCESS_KEY"),
        config=Config(signature_version="s3v4", s3={"addressing_style": "virtual"},
                      connect_timeout=4, read_timeout=12, retries={"max_attempts": 1},
                      request_checksum_calculation="when_required")
    ), env("BUCKET")


def latest(client, bucket):
    try:
        obj = client.get_object(Bucket=bucket, Key=LATEST)
        return Package.model_validate_json(obj["Body"].read(2048))
    except client.exceptions.NoSuchKey:
        return None


def stable(session, response):
    from desktop_access import authorize, bearer
    authorize(bearer(session))
    response.headers["Cache-Control"] = "no-store, private"


@router.get("/latest")
def download(response: Response, authorization: Optional[str] = Header(None)):
    stable(authorization, response)
    try:
        client, bucket = storage()
        item = latest(client, bucket)
        if not item:
            return {"version": None}
        url = client.generate_presigned_url("get_object", Params={"Bucket": bucket, "Key": item.key()}, ExpiresIn=300)
        return dict(item.model_dump(), url=url)
    except Exception:
        raise HTTPException(503, "Release unavailable") from None


@router.post("/prepare")
def prepare(item: Package, response: Response, token: str = Depends(owner_only)):
    response.headers["Cache-Control"] = "no-store"
    try:
        client, bucket = storage()
        url = client.generate_presigned_url("put_object",
            Params={"Bucket": bucket, "Key": item.key(), "ContentLength": item.size}, ExpiresIn=900)
        return {"url": url}
    except Exception:
        raise HTTPException(503, "Release unavailable") from None


@router.post("/publish")
def publish(item: Package, response: Response, token: str = Depends(owner_only)):
    response.headers["Cache-Control"] = "no-store"
    try:
        client, bucket = storage()
        old = latest(client, bucket)
        if old and tuple(map(int, item.version.split("."))) <= tuple(map(int, old.version.split("."))):
            if item == old:
                return {"version": old.version}
            raise HTTPException(409, "A newer or equal version exists")
        if client.head_object(Bucket=bucket, Key=item.key())["ContentLength"] != item.size:
            raise HTTPException(409, "Incomplete upload")
        client.put_object(Bucket=bucket, Key=LATEST, Body=item.model_dump_json().encode(),
                          ContentType="application/json", CacheControl="no-store")
        return {"version": item.version}
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(503, "Release unavailable") from None
