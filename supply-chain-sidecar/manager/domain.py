import base64
from datetime import datetime
import hashlib
import os
import re
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator

MODEL = r'^[A-Za-z0-9_-][A-Za-z0-9_.:-]*(/[A-Za-z0-9_-][A-Za-z0-9_.:-]*)*$'
Model = Annotated[str, Field(pattern=MODEL, max_length=200)]
Name = Annotated[str, Field(min_length=1, max_length=120, pattern=r'^[^\x00-\x1f<>]+$')]
Money = Annotated[float, Field(ge=0, le=1e12)]
Limit = Annotated[int, Field(gt=0, le=2147483647)]


class Input(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, allow_inf_nan=False)


class Supplier(Input):
    name: Name
    base_url: str
    api_format: Literal['openai', 'anthropic', 'gemini']
    enabled: bool = True

    @field_validator('base_url')
    @classmethod
    def origin(cls, value):
        if not re.fullmatch(r'https://[a-zA-Z0-9.-]+(:[0-9]{1,5})?(/v1)?/?', value):
            raise ValueError('HTTPS origin required')
        url = urlsplit(value)
        host = url.hostname or ''
        if len(host) > 253 or '.' not in host or not host.split('.')[-1].isalpha() or any(
                not re.fullmatch(r'[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?', part) for part in host.split('.')):
            raise ValueError('DNS name required')
        if host.endswith(('.localhost', '.local', '.internal')) or url.port == 0:
            raise ValueError('Public origin required')
        return 'https://' + url.netloc.lower()


class Rates(Input):
    input: Money
    output: Money
    write_5m: Money
    write_1h: Money
    cache_read: Money


class Prices(Input):
    purchase: Rates
    sale: Rates


class Key(Input):
    supplier_id: str
    name: Name
    purpose: Literal['coding', 'distill', 'lab']
    tier: Literal['vip', 'official', 'lab']
    resource: Literal['', 'Provider A', 'Provider B', 'Provider C', 'Provider D'] = ''
    models: list[Model] = Field(default_factory=list, max_length=256)
    enabled: bool = False
    max_parallel: Limit = 1
    rpm: Limit = 10
    tpm: Limit = 10000
    allow_probe: bool = False
    allow_batch: bool = False
    expires_at: int | None = Field(None, gt=0, le=253402300799)
    daily_budget: Money | None = None
    balance: Money | None = None
    input_price: Money = 0
    output_price: Money = 0
    price_plans: dict[Model, dict[Literal['standard', 'fast', 'batch'], Prices]] = Field(default_factory=dict)

    @field_validator('price_plans')
    @classmethod
    def exact_models(cls, plans, info):
        if plans.keys() - set(info.data.get('models', ())):
            raise ValueError('Price plan must match an authorized model')
        if any('standard' not in modes for modes in plans.values()):
            raise ValueError('Standard prices required')
        return plans

    @field_validator('max_parallel', 'rpm', 'tpm', 'input_price', 'output_price', mode='before')
    @classmethod
    def blank_fields(cls, value, info):
        return cls.model_fields[info.field_name].default if value is None else value

    @field_validator('allow_batch')
    @classmethod
    def batch_permission(cls, value, info):
        if value and info.data.get('purpose') == 'coding':
            raise ValueError('Coding is interactive only')
        return value

    @field_validator('models')
    @classmethod
    def unique(cls, values):
        return list(dict.fromkeys(values))

    @field_validator('expires_at', mode='before')
    @classmethod
    def utc(cls, value):
        if isinstance(value, str):
            dt = datetime.fromisoformat(value)
            if dt.tzinfo is None:
                raise ValueError('Timezone required')
            return int(dt.timestamp())
        return value


class Credential(Key):
    api_key: SecretStr

    @field_validator('api_key')
    @classmethod
    def printable(cls, value):
        if not re.fullmatch(r'[!-~]{1,8192}', value.get_secret_value()):
            raise ValueError('Invalid credential')
        return value


def encrypt(cipher, secret):
    nonce = os.urandom(12)
    return base64.b64encode(nonce + cipher.encrypt(nonce, secret.encode(), None)).decode()


def decrypt(cipher, encoded):
    raw = base64.b64decode(encoded, validate=True)
    return cipher.decrypt(raw[:12], raw[12:], None).decode()


def blocked(key, supplier, now):
    if not supplier['enabled'] or not key['enabled']:
        return 'disabled'
    if key['purpose'] == 'distill' and not key['allow_batch']:
        return 'batch_not_authorized'
    if key['expires_at'] is not None and key['expires_at'] <= now:
        return 'expired'
    if key['balance'] == 0 or key['daily_budget'] == 0:
        return 'insufficient_funds'
    return None


def node_id(key_id, model):
    return 'managed-' + hashlib.sha256(f'{key_id}:{model}'.encode()).hexdigest()[:32]


def deployments(key, supplier, quarantine):
    for model in sorted(key['models']):
        ident = node_id(key['id'], model)
        if ident in quarantine or key['id'] in quarantine:
            continue
        fields = {k: key[k] for k in Key.model_fields if k in key and k not in ('supplier_id', 'name', 'models', 'enabled', 'price_plans')}
        if not fields.get('resource'):
            fields.pop('resource', None)
        if fields.get('resource') and model == 'claude-haiku-5-5':
            from scripts.configure_vendor_trials import LABELS
            from scripts.vendor_claude_rates import quote
            source = next(n for n, label in LABELS.items() if label == fields['resource'])
            fields['long_rates'] = quote(source, 'haiku-5-5', True)['standard']
        if key.get('price_plans'):
            fields['price_plans'] = key['price_plans']
        yield dict(fields, id=ident, key_id=key['id'], api_base=supplier['base_url'],
                   api_format=supplier['api_format'], model=model, upstream_model=model,
                   api_key_env='SUPPLY_' + ident.replace('-', '_').upper(), encrypted_key=key['encrypted_key'])
