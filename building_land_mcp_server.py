"""
건축물대장 · 법정동코드 · 토지이용규제(브이월드) 통합 원격 MCP 서버 (FastMCP / Streamable HTTP)

연동 공식 OpenAPI 3종:
  1. 국토교통부_건축HUB_건축물대장정보 서비스 (공공데이터포털, 자동승인)
     - https://www.data.go.kr/data/15134735/openapi.do
     - 표제부, 총괄표제부, 기본개요, 층별개요, 지역지구구역, 부속지번 조회
  2. 행정안전부_행정표준코드_법정동코드 (공공데이터포털, 자동승인)
     - https://www.data.go.kr/data/15077871/openapi.do
     - 주소(시·군·구·읍·면·동·리) -> 10자리 법정동코드(sigunguCd + bjdongCd) 자동 변환
  3. 브이월드(V-World) 국가중점데이터 토지이용계획·토지특성 OpenAPI (선택, 무료)
     - https://www.vworld.kr (오픈API > 인증키 발급)
     - 19자리 PNU 기준 용도지역·지구·구역(국립공원·문화재보호구역 등), 지목, 면적, 도로접면 조회

환경변수:
  - DATA_GO_KR_API_KEY (필수): 공공데이터포털 일반 인증키 (기존 조달청/보조금24 키 재사용 가능)
  - VWORLD_API_KEY     (선택): 브이월드 무료 인증키 (미설정 시 법정동코드·건축물대장 기능만 정상 동작)
  - HOST               (선택): 바인딩 호스트 (기본값 0.0.0.0)
  - PORT               (선택): 서비스 포트 (기본값 8000, Render/Cloud Run 자동 인식)
  - MCP_AUTH_TOKEN     (선택): 설정 시 Authorization: Bearer <token> 검증 활성화
"""

from __future__ import annotations

import os
import re
import xml.etree.ElementTree as ET
from typing import Any, Dict, List, Optional
from urllib.parse import unquote

import httpx
import uvicorn
from fastmcp import FastMCP
from starlette.requests import Request
from starlette.responses import JSONResponse

DEFAULT_TIMEOUT = 30.0

# 공식 엔드포인트
BLD_HUB_BASE_URL = "https://apis.data.go.kr/1613000/BldRgstHubService"
STAN_REGIN_URL = "https://apis.data.go.kr/1741000/StanReginCd/getStanReginCdList"
VWORLD_NED_BASE_URL = "https://api.vworld.kr/ned/data"

RTMS_BASE_URL = "https://apis.data.go.kr/1613000"
RTMS_ENDPOINTS = {
    "land": (
        f"{RTMS_BASE_URL}/RTMSDataSvcLandTrade/getRTMSDataSvcLandTrade",
        "국토교통부_토지 매매 실거래가 자료 (https://www.data.go.kr/data/15126466/openapi.do)",
    ),
    "detached": (
        f"{RTMS_BASE_URL}/RTMSDataSvcSHTrade/getRTMSDataSvcSHTrade",
        "국토교통부_단독/다가구 매매 실거래가 자료 (https://www.data.go.kr/data/15126465/openapi.do)",
    ),
    "apt": (
        f"{RTMS_BASE_URL}/RTMSDataSvcAptTrade/getRTMSDataSvcAptTrade",
        "국토교통부_아파트 매매 실거래가 자료 (https://www.data.go.kr/data/15126469/openapi.do)",
    ),
    "villa": (
        f"{RTMS_BASE_URL}/RTMSDataSvcRHTrade/getRTMSDataSvcRHTrade",
        "국토교통부_연립다세대 매매 실거래가 자료 (https://www.data.go.kr/data/15126467/openapi.do)",
    ),
    "commercial": (
        f"{RTMS_BASE_URL}/RTMSDataSvcNrgTrade/getRTMSDataSvcNrgTrade",
        "국토교통부_상업업무용 부동산 매매 실거래가 자료 (https://www.data.go.kr/data/15126463/openapi.do)",
    ),
}

BLD_OPERATIONS = {
    "title": ("getBrTitleInfo", "표제부"),
    "recap": ("getBrRecapTitleInfo", "총괄표제부"),
    "basis": ("getBrBasisOulnInfo", "기본개요"),
    "floor": ("getBrFlrOulnInfo", "층별개요"),
    "zone": ("getBrJijiguInfo", "지역지구구역"),
    "attached_jibun": ("getBrAtchJibunInfo", "부속지번"),
}

mcp = FastMCP(
    name="Building Land MCP",
    instructions=(
        "국토교통부 건축HUB 건축물대장(표제부·층별개요·지역지구구역), 행정안전부 법정동코드, "
        "브이월드 토지이용계획·토지특성(용도지역·지구·구역, 지목, 면적, 도로접면, 개별공시지가)과 국토교통부 부동산 실거래가(토지·단독/다가구·아파트·연립다세대·상업업무용 매매)를 실시간 조회합니다. "
        "지번 주소만 알고 있으면 lookup_building_by_address 또는 search_legal_dong_code로 법정동코드와 19자리 PNU를 먼저 확보하세요."
    ),
)


def _get_data_go_kr_key() -> str:
    raw = os.environ.get("DATA_GO_KR_API_KEY", "").strip()
    if not raw:
        raise RuntimeError(
            "환경변수 DATA_GO_KR_API_KEY가 설정되어 있지 않습니다. "
            "공공데이터포털(https://www.data.go.kr) 일반 인증키를 설정하세요."
        )
    return unquote(raw)


def _get_vworld_key() -> str:
    key = os.environ.get("VWORLD_API_KEY", "").strip()
    if not key:
        raise RuntimeError(
            "환경변수 VWORLD_API_KEY가 설정되어 있지 않습니다. "
            "브이월드(https://www.vworld.kr)에서 무료 오픈API 인증키를 발급받아 Render 환경변수에 추가하세요."
        )
    return key


def _parse_xml_error(text: str) -> Optional[str]:
    if "<errMsg>" in text or "<returnAuthMsg>" in text:
        err_msg = re.search(r"<errMsg>(.*?)</errMsg>", text, re.S)
        auth_msg = re.search(r"<returnAuthMsg>(.*?)</returnAuthMsg>", text, re.S)
        code = re.search(r"<returnReasonCode>(.*?)</returnReasonCode>", text, re.S)
        parts = [
            f"코드={code.group(1).strip()}" if code else "",
            auth_msg.group(1).strip() if auth_msg else "",
            err_msg.group(1).strip() if err_msg else "",
        ]
        msg = " / ".join(p for p in parts if p)
        return (
            f"공공데이터포털 API 오류 ({msg}). "
            "해당 OpenAPI(건축HUB 건축물대장정보 / 행정표준코드 법정동코드)의 활용신청 승인 여부를 확인하세요."
        )
    return None


def _pad4(val: str) -> str:
    digits = re.sub(r"\D", "", str(val or ""))
    return digits.zfill(4)[:4] if digits else "0000"


def _make_pnu(sigungu_cd: str, bjdong_cd: str, bun: str, ji: str = "0", is_mountain: bool = False) -> str:
    sg = re.sub(r"\D", "", sigungu_cd).zfill(5)[:5]
    bj = re.sub(r"\D", "", bjdong_cd).zfill(5)[:5]
    san = "2" if is_mountain else "1"
    return f"{sg}{bj}{san}{_pad4(bun)}{_pad4(ji)}"


def _extract_data_go_items(payload: Any) -> Dict[str, Any]:
    if not isinstance(payload, dict):
        return {"total_count": 0, "items": []}
    resp = payload.get("response", payload)
    header = resp.get("header", {}) if isinstance(resp, dict) else {}
    code = str(header.get("resultCode", "00"))
    msg = str(header.get("resultMsg", ""))
    if code not in {"00", "0", ""}:
        raise RuntimeError(f"공공데이터포털 API 오류 [{code}]: {msg}")

    body = resp.get("body", {}) if isinstance(resp, dict) else {}
    total_count = int(body.get("totalCount", 0) or 0)
    raw_items = body.get("items", [])
    if isinstance(raw_items, dict):
        raw_items = raw_items.get("item", [])
    if isinstance(raw_items, dict):
        raw_items = [raw_items]
    elif not isinstance(raw_items, list):
        raw_items = []
    return {
        "total_count": total_count,
        "page_no": int(body.get("pageNo", 1) or 1),
        "num_of_rows": int(body.get("numOfRows", len(raw_items)) or len(raw_items)),
        "items": raw_items,
    }


@mcp.custom_route("/health", methods=["GET"])
async def health_check(_request: Request) -> JSONResponse:
    """클라우드 배포(Render, Cloud Run 등)용 헬스체크 엔드포인트."""
    return JSONResponse(
        {
            "status": "ok",
            "service": "building-land-mcp-server",
            "data_go_kr_key_configured": bool(os.environ.get("DATA_GO_KR_API_KEY", "").strip()),
            "vworld_key_configured": bool(os.environ.get("VWORLD_API_KEY", "").strip()),
        }
    )


@mcp.tool()
def build_pnu(
    sigungu_cd: str,
    bjdong_cd: str,
    bun: str,
    ji: str = "0",
    is_mountain: bool = False,
) -> Dict[str, Any]:
    """법정동코드(시군구 5자리 + 읍면동 5자리)와 지번으로 19자리 필지고유번호(PNU)를 생성합니다.

    Args:
        sigungu_cd: 시군구코드 5자리 (예: 거제시 "48310")
        bjdong_cd: 법정동코드 5자리 (예: 남부면 갈곶리 "36021")
        bun: 본번 (예: "20" -> "0020")
        ji: 부번 (없으면 "0" -> "0000")
        is_mountain: 산 지번이면 True("2"), 일반 대지면 False("1")
    """
    pnu = _make_pnu(sigungu_cd, bjdong_cd, bun, ji, is_mountain)
    return {
        "pnu": pnu,
        "sigungu_cd": pnu[:5],
        "bjdong_cd": pnu[5:10],
        "plat_gb_cd_for_building_hub": "1" if is_mountain else "0",
        "bun": pnu[11:15],
        "ji": pnu[15:19],
    }


@mcp.tool()
async def search_legal_dong_code(
    address_keyword: str,
    page_no: int = 1,
    num_of_rows: int = 20,
) -> Dict[str, Any]:
    """주소명(시·군·구·읍·면·동·리)으로 10자리 법정동코드(sigunguCd + bjdongCd)를 조회합니다.

    Args:
        address_keyword: 주소 검색어 (예: "경상남도 거제시 남부면 갈곶리", "거제시 남부면")
        page_no: 페이지 번호 (기본 1)
        num_of_rows: 페이지당 결과 수 (1~100, 기본 20)
    """
    kw = address_keyword.strip()
    if not kw:
        raise ValueError("address_keyword를 입력하세요.")

    params = {
        "serviceKey": _get_data_go_kr_key(),
        "pageNo": max(1, page_no),
        "numOfRows": max(1, min(num_of_rows, 100)),
        "type": "json",
        "locatadd_nm": kw,
    }
    async with httpx.AsyncClient(timeout=DEFAULT_TIMEOUT, follow_redirects=True) as client:
        resp = await client.get(STAN_REGIN_URL, params=params)
        resp.raise_for_status()
        text = resp.text.strip()

    xml_err = _parse_xml_error(text)
    if xml_err:
        raise RuntimeError(xml_err)

    payload = resp.json()
    # StanReginCd 응답은 {"StanReginCd": [{"head": ...}, {"row": [...]}]} 형태
    rows: List[Dict[str, Any]] = []
    if isinstance(payload, dict) and "StanReginCd" in payload:
        for block in payload.get("StanReginCd", []):
            if isinstance(block, dict) and "row" in block:
                raw_rows = block["row"]
                if isinstance(raw_rows, list):
                    rows.extend(raw_rows)
                elif isinstance(raw_rows, dict):
                    rows.append(raw_rows)
    elif isinstance(payload, dict):
        rows = _extract_data_go_items(payload).get("items", [])

    parsed = []
    for r in rows:
        reg_cd = str(r.get("region_cd", "")).strip()
        parsed.append(
            {
                "region_cd": reg_cd,
                "sigungu_cd": reg_cd[:5] if len(reg_cd) >= 5 else "",
                "bjdong_cd": reg_cd[5:10] if len(reg_cd) >= 10 else "",
                "locatadd_nm": r.get("locatadd_nm"),
                "sido_cd": r.get("sido_cd"),
                "sgg_cd": r.get("sgg_cd"),
                "umd_cd": r.get("umd_cd"),
                "ri_cd": r.get("ri_cd"),
            }
        )

    return {
        "service": "행정안전부_행정표준코드_법정동코드",
        "keyword": kw,
        "count": len(parsed),
        "items": parsed,
    }


@mcp.tool()
async def get_building_title(
    sigungu_cd: str,
    bjdong_cd: str,
    bun: str,
    ji: str = "0",
    plat_gb_cd: str = "0",
    info_type: str = "title",
    page_no: int = 1,
    num_of_rows: int = 20,
) -> Dict[str, Any]:
    """국토교통부 건축HUB 건축물대장(표제부·총괄표제부·층별개요·지역지구구역 등)을 조회합니다.

    Args:
        sigungu_cd: 시군구코드 5자리 (search_legal_dong_code로 조회)
        bjdong_cd: 법정동코드 5자리 (search_legal_dong_code로 조회)
        bun: 본번 (예: "20", 자동 4자리 0채움)
        ji: 부번 (기본 "0", 자동 4자리 0채움)
        plat_gb_cd: 대지구분코드 ("0" 대지, "1" 산, "2" 블록)
        info_type: 조회 유형
            - "title"          : 표제부 (면적·주용도·구조·층수·사용승인일, 기본)
            - "recap"          : 총괄표제부
            - "basis"          : 기본개요
            - "floor"          : 층별개요
            - "zone"           : 지역지구구역 (해당 건축물의 용도지역·지구·구역)
            - "attached_jibun" : 부속지번
        page_no: 페이지 번호 (기본 1)
        num_of_rows: 페이지당 결과 수 (1~100, 기본 20)
    """
    op, label = BLD_OPERATIONS.get(info_type.lower(), BLD_OPERATIONS["title"])
    bun4 = _pad4(bun)
    ji4 = _pad4(ji)
    params = {
        "serviceKey": _get_data_go_kr_key(),
        "sigunguCd": re.sub(r"\D", "", sigungu_cd).zfill(5)[:5],
        "bjdongCd": re.sub(r"\D", "", bjdong_cd).zfill(5)[:5],
        "platGbCd": plat_gb_cd if plat_gb_cd in {"0", "1", "2"} else "0",
        "bun": bun4,
        "ji": ji4,
        "pageNo": max(1, page_no),
        "numOfRows": max(1, min(num_of_rows, 100)),
        "_type": "json",
    }

    async with httpx.AsyncClient(timeout=DEFAULT_TIMEOUT, follow_redirects=True) as client:
        resp = await client.get(f"{BLD_HUB_BASE_URL}/{op}", params=params)
        resp.raise_for_status()
        text = resp.text.strip()

    xml_err = _parse_xml_error(text)
    if xml_err:
        raise RuntimeError(xml_err)

    result = _extract_data_go_items(resp.json())
    pnu = _make_pnu(
        params["sigunguCd"],
        params["bjdongCd"],
        bun4,
        ji4,
        is_mountain=(params["platGbCd"] == "1"),
    )
    return {
        "service": f"국토교통부_건축HUB_건축물대장정보 ({label})",
        "operation": op,
        "pnu": pnu,
        **result,
    }


@mcp.tool()
async def lookup_building_by_address(
    address_dong: str,
    bun: str,
    ji: str = "0",
    is_mountain: bool = False,
) -> Dict[str, Any]:
    """법정동 주소명과 지번만으로 법정동코드 변환 -> 건축물대장 표제부 및 지역지구구역을 한 번에 조회합니다.

    Args:
        address_dong: 법정동(리) 주소명 (예: "경상남도 거제시 남부면 갈곶리")
        bun: 본번 (예: "20")
        ji: 부번 (없으면 "0")
        is_mountain: 산 지번이면 True, 일반 대지면 False
    """
    dong_res = await search_legal_dong_code(address_keyword=address_dong, num_of_rows=10)
    candidates = [it for it in dong_res["items"] if len(it.get("region_cd", "")) == 10]
    if not candidates:
        return {
            "found": False,
            "message": f"'{address_dong}'에 일치하는 법정동코드를 찾지 못했습니다. 시·군·구·읍·면·동(리) 이름을 정확히 입력하세요.",
            "candidates": [],
        }

    # 가장 구체적인 하위 행정구역(리/동 코드가 00이 아닌 항목 우선) 선택
    best = next((c for c in candidates if c["bjdong_cd"] != "00000"), candidates[0])
    plat_gb_cd = "1" if is_mountain else "0"

    title_res = await get_building_title(
        sigungu_cd=best["sigungu_cd"],
        bjdong_cd=best["bjdong_cd"],
        bun=bun,
        ji=ji,
        plat_gb_cd=plat_gb_cd,
        info_type="title",
    )
    zone_res = await get_building_title(
        sigungu_cd=best["sigungu_cd"],
        bjdong_cd=best["bjdong_cd"],
        bun=bun,
        ji=ji,
        plat_gb_cd=plat_gb_cd,
        info_type="zone",
    )

    return {
        "found": True,
        "matched_address": best["locatadd_nm"],
        "sigungu_cd": best["sigungu_cd"],
        "bjdong_cd": best["bjdong_cd"],
        "pnu": title_res["pnu"],
        "building_title_count": title_res["total_count"],
        "building_titles": title_res["items"],
        "building_zone_count": zone_res["total_count"],
        "building_zones": zone_res["items"],
    }


@mcp.tool()
async def get_land_use_regulations(
    pnu: str,
    page_no: int = 1,
    num_of_rows: int = 50,
) -> Dict[str, Any]:
    """브이월드(V-World) 토지이용계획 속성조회로 필지별 용도지역·지구·구역(국립공원·문화재보호구역 등)을 조회합니다.

    Args:
        pnu: 19자리 필지고유번호 (lookup_building_by_address 또는 build_pnu로 생성)
        page_no: 페이지 번호 (기본 1)
        num_of_rows: 페이지당 결과 수 (1~100, 기본 50)
    """
    pnu_clean = re.sub(r"\D", "", pnu)
    if len(pnu_clean) != 19:
        raise ValueError(f"pnu는 19자리 숫자여야 합니다 (현재 {len(pnu_clean)}자리). build_pnu 또는 lookup_building_by_address를 사용하세요.")

    params = {
        "key": _get_vworld_key(),
        "pnu": pnu_clean,
        "format": "json",
        "numOfRows": max(1, min(num_of_rows, 100)),
        "pageNo": max(1, page_no),
    }
    async with httpx.AsyncClient(timeout=DEFAULT_TIMEOUT, follow_redirects=True) as client:
        resp = await client.get(f"{VWORLD_NED_BASE_URL}/getLandUseAttr", params=params)
        resp.raise_for_status()
        payload = resp.json()

    container = payload.get("landUses", {}) if isinstance(payload, dict) else {}
    fields = container.get("field", [])
    if isinstance(fields, dict):
        fields = [fields]
    elif not isinstance(fields, list):
        fields = []

    compact = [
        {
            "pnu": f.get("pnu"),
            "ld_code_nm": f.get("ldCodeNm"),
            "mnnm_slno": f.get("mnnmSlno"),
            "prpos_area_dstrc_code": f.get("prposAreaDstrcCode"),
            "prpos_area_dstrc_nm": f.get("prposAreaDstrcCodeNm"),
            "cnflc_at_nm": f.get("cnflcAtNm"),
            "regstr_se_nm": f.get("regstrSeCodeNm"),
            "last_updt_dt": f.get("lastUpdtDt"),
        }
        for f in fields
    ]

    return {
        "service": "브이월드(V-World) 토지이용계획 속성정보",
        "pnu": pnu_clean,
        "total_count": int(container.get("totalCount", len(compact)) or len(compact)),
        "items": compact,
    }


@mcp.tool()
async def get_land_characteristics(
    pnu: str,
    stdr_year: str = "",
    page_no: int = 1,
    num_of_rows: int = 20,
) -> Dict[str, Any]:
    """브이월드(V-World) 토지특성정보(지목, 면적, 용도지역, 토지이용상황, 도로접면, 공시지가 등)를 조회합니다.

    Args:
        pnu: 19자리 필지고유번호
        stdr_year: 기준연도 YYYY (선택, 비우면 최신 포함 전체)
        page_no: 페이지 번호 (기본 1)
        num_of_rows: 페이지당 결과 수 (1~100, 기본 20)
    """
    pnu_clean = re.sub(r"\D", "", pnu)
    if len(pnu_clean) != 19:
        raise ValueError(f"pnu는 19자리 숫자여야 합니다 (현재 {len(pnu_clean)}자리).")

    params: Dict[str, Any] = {
        "key": _get_vworld_key(),
        "pnu": pnu_clean,
        "format": "json",
        "numOfRows": max(1, min(num_of_rows, 100)),
        "pageNo": max(1, page_no),
    }
    if stdr_year.strip():
        params["stdrYear"] = stdr_year.strip()

    async with httpx.AsyncClient(timeout=DEFAULT_TIMEOUT, follow_redirects=True) as client:
        resp = await client.get(f"{VWORLD_NED_BASE_URL}/getLandCharacteristics", params=params)
        resp.raise_for_status()
        payload = resp.json()

    container = payload.get("landCharacteristicss", {}) if isinstance(payload, dict) else {}
    fields = container.get("field", [])
    if isinstance(fields, dict):
        fields = [fields]
    elif not isinstance(fields, list):
        fields = []

    compact = [
        {
            "pnu": f.get("pnu"),
            "stdr_year": f.get("stdrYear"),
            "ld_code_nm": f.get("ldCodeNm"),
            "mnnm_slno": f.get("mnnmSlno"),
            "lndcgr_nm": f.get("lndcgrCodeNm"),
            "lndpcl_ar_sqm": f.get("lndpclAr"),
            "prpos_area1_nm": f.get("prposArea1Nm"),
            "prpos_area2_nm": f.get("prposArea2Nm"),
            "lad_use_sittn_nm": f.get("ladUseSittnNm"),
            "tpgrph_hg_nm": f.get("tpgrphHgCodeNm"),
            "tpgrph_frm_nm": f.get("tpgrphFrmCodeNm"),
            "road_side_nm": f.get("roadSideCodeNm"),
            "pblntf_pclnd": f.get("pblntfPclnd"),
        }
        for f in fields
    ]

    return {
        "service": "브이월드(V-World) 토지특성정보",
        "pnu": pnu_clean,
        "total_count": int(container.get("totalCount", len(compact)) or len(compact)),
        "items": compact,
    }



def _parse_rtms_xml(text: str) -> Dict[str, Any]:
    root = ET.fromstring(text.encode("utf-8"))
    code_el = root.find(".//header/resultCode")
    msg_el = root.find(".//header/resultMsg")
    code = (code_el.text or "").strip() if code_el is not None else ""
    msg = (msg_el.text or "").strip() if msg_el is not None else ""
    if code and code not in {"00", "000", "0000", "0"}:
        raise RuntimeError(f"실거래가 API 오류 [{code}]: {msg}")

    total_el = root.find(".//body/totalCount")
    total_count = int((total_el.text or "0").strip()) if total_el is not None and (total_el.text or "").strip().isdigit() else 0

    rows: List[Dict[str, str]] = []
    for item_el in root.findall(".//body/items/item"):
        row: Dict[str, str] = {}
        for child in item_el:
            val = " ".join((child.text or "").split()).strip()
            if val:
                row[child.tag] = val
        if row:
            rows.append(row)
    return {"total_count": total_count or len(rows), "items": rows}


@mcp.tool()
async def get_real_estate_transactions(
    property_type: str = "land",
    lawd_cd: str = "48310",
    deal_ymd: str = "",
    dong_keyword: str = "",
    page_no: int = 1,
    num_of_rows: int = 100,
) -> Dict[str, Any]:
    """국토교통부 부동산 매매 실거래가(토지·단독/다가구·아파트·연립다세대·상업업무용)를 조회합니다.

    Args:
        property_type: 유형 선택
            - 'land': 토지 매매 실거래가
            - 'detached': 단독/다가구 매매 실거래가
            - 'apt': 아파트 매매 실거래가
            - 'villa': 연립다세대 매매 실거래가
            - 'commercial': 상업업무용 부동산 매매 실거래가
        lawd_cd: 5자리 시군구 법정동코드 (예: 거제시='48310') 또는 지역명(예: '경남 거제시' 입력 시 자동 변환)
        deal_ymd: 거래연월 6자리 YYYYMM (예: '202611')
        dong_keyword: 읍·면·동 이름 필터 (예: '남부면', '아주동', 비우면 시군구 전체)
        page_no: 페이지 번호 (기본 1)
        num_of_rows: 페이지당 결과 수 (기본 100, 최대 1000)
    """
    ptype = property_type.strip().lower()
    if ptype not in RTMS_ENDPOINTS:
        raise ValueError(f"property_type은 {list(RTMS_ENDPOINTS.keys())} 중 하나여야 합니다.")

    ym = re.sub(r"\D", "", deal_ymd)
    if len(ym) != 6:
        raise ValueError("deal_ymd는 6자리 연월(YYYYMM, 예: '202611')이어야 합니다.")

    # 지역명이 들어온 경우 법정동코드 앞 5자리 자동 변환
    resolved_lawd = re.sub(r"\D", "", lawd_cd)
    if len(resolved_lawd) < 5:
        dong_res = await search_legal_dong_code(keyword=lawd_cd.strip(), num_of_rows=10)
        if not dong_res.get("items"):
            raise ValueError(f"'{lawd_cd}'의 5자리 시군구 법정동코드를 찾을 수 없습니다. (예: 거제시='48310')")
        resolved_lawd = str(dong_res["items"][0]["sigungu_cd"])
    else:
        resolved_lawd = resolved_lawd[:5]

    url, service_desc = RTMS_ENDPOINTS[ptype]
    params = {
        "serviceKey": _get_data_go_kr_key(),
        "LAWD_CD": resolved_lawd,
        "DEAL_YMD": ym,
        "pageNo": max(1, int(page_no)),
        "numOfRows": max(1, min(int(num_of_rows), 1000)),
        "type": "json",
    }

    async with httpx.AsyncClient(timeout=DEFAULT_TIMEOUT, follow_redirects=True) as client:
        resp = await client.get(url, params=params)
        resp.raise_for_status()
        text = resp.text.strip()

    xml_err = _parse_xml_error(text)
    if xml_err:
        raise RuntimeError(f"{xml_err} (필요 서비스: {service_desc})")

    if text.startswith("{"):
        payload = resp.json()
        body = payload.get("response", {}).get("body", {})
        header = payload.get("response", {}).get("header", {})
        code = str(header.get("resultCode", "00")).strip()
        if code and code not in {"00", "000", "0000", "0"}:
            raise RuntimeError(f"실거래가 API 오류 [{code}]: {header.get('resultMsg', '')} ({service_desc})")
        total_count = int(body.get("totalCount", 0) or 0)
        raw_items = body.get("items", {})
        if isinstance(raw_items, dict):
            items = raw_items.get("item", [])
        elif isinstance(raw_items, list):
            items = raw_items
        else:
            items = []
        if isinstance(items, dict):
            items = [items]
    elif text.startswith("<"):
        parsed = _parse_rtms_xml(text)
        total_count = parsed["total_count"]
        items = parsed["items"]
    else:
        raise RuntimeError(f"실거래가 API 응답 파싱 불가: {text[:200]}")

    kw = dong_keyword.strip().lower()
    if kw:
        items = [
            row for row in items
            if any(kw in str(v).lower() for v in row.values() if v is not None)
        ]

    return {
        "service": service_desc,
        "property_type": ptype,
        "lawd_cd": resolved_lawd,
        "deal_ymd": ym,
        "dong_keyword": dong_keyword or None,
        "matched_count": len(items),
        "total_count": total_count,
        "page_no": max(1, int(page_no)),
        "items": items,
    }


def _wrap_bearer_auth(asgi_app: Any) -> Any:
    """MCP_AUTH_TOKEN 환경변수가 설정된 경우 Bearer 토큰 인증 적용."""
    token = os.environ.get("MCP_AUTH_TOKEN", "").strip()
    if not token:
        return asgi_app

    async def middleware(scope: Dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") == "http" and scope.get("path") != "/health":
            headers = {k.decode("latin1").lower(): v.decode("latin1") for k, v in scope.get("headers", [])}
            if headers.get("authorization", "") != f"Bearer {token}":
                response = JSONResponse({"error": "Unauthorized"}, status_code=401)
                await response(scope, receive, send)
                return
        await asgi_app(scope, receive, send)

    return middleware


app = _wrap_bearer_auth(mcp.http_app(path="/mcp"))


if __name__ == "__main__":
    host = os.environ.get("HOST", "0.0.0.0")
    port = int(os.environ.get("PORT", "8000"))
    uvicorn.run(app, host=host, port=port)
