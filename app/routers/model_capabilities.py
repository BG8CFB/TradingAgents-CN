"""分析模型的角色选项、默认选择和公开能力信息。"""

import asyncio
import logging

from fastapi import APIRouter, Depends, HTTPException

from app.core.response import ok
from app.llm.providers import analysis_model_catalog
from app.routers.auth_db import get_current_user
from app.services.model_capability_service import get_model_capability_service, resolve_analysis_models

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/model-capabilities", tags=["Model Capabilities"])


@router.get("/options")
async def analysis_model_choices(current_user: dict = Depends(get_current_user)):
    """返回当前可选角色、显示标签及缺省选择。空角色保留空列表，读取失败返回 503。"""
    try:
        options, labels = await analysis_model_catalog()
        analyst, debate = await resolve_analysis_models(options=options)
        return ok({**options, "labels": labels, "analyst_model": analyst, "debate_model": debate})
    except Exception as exc:
        logger.exception("读取分析模型选项失败")
        raise HTTPException(status_code=503, detail="模型列表暂不可用，请稍后重试") from exc


@router.post("/recommend", response_model=dict)
async def recommend_models(current_user: dict = Depends(get_current_user)):
    """兼容原模型对推荐接口。两种角色都可选时才返回完整推荐。"""
    try:
        analyst, debate = await resolve_analysis_models()
        if not analyst or not debate:
            raise HTTPException(status_code=400, detail="请先为分析师和辩论两个角色启用对话模型")
        service = get_model_capability_service()
        analyst_info = await asyncio.to_thread(service.get_model_config, analyst)
        debate_info = analyst_info if analyst == debate else await asyncio.to_thread(service.get_model_config, debate)
        return ok({
            "analyst_model": analyst,
            "debate_model": debate,
            "analyst_model_info": analyst_info,
            "debate_model_info": debate_info,
            "reason": "优先使用系统设置中适用于该角色的模型，未指定时按模型优先级选择。",
        }, "模型推荐成功")
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("获取模型推荐失败")
        raise HTTPException(status_code=503, detail="模型推荐暂不可用，请稍后重试") from exc


@router.get("/model/{model_name:path}", response_model=dict)
async def get_model_capability(model_name: str, current_user: dict = Depends(get_current_user)):
    """按模型名称返回能力与适用角色，查询失败返回 500。"""
    try:
        config = await asyncio.to_thread(get_model_capability_service().get_model_config, model_name)
        return ok(config, f"获取模型 {model_name} 能力信息成功")
    except Exception as exc:
        logger.exception("获取模型能力信息失败")
        raise HTTPException(status_code=500, detail="获取模型能力信息失败") from exc

