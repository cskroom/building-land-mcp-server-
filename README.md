# Building Land MCP (건축물대장 · 토지이용규제 · 공시지가 · 실거래가 원격 MCP 서버)

국토교통부 건축HUB 건축물대장, 행정안전부 법정동코드, 브이월드 토지이용계획·토지특성(개별공시지가 포함), 국토교통부 부동산 매매 실거래가(토지·단독/다가구·아파트·연립다세대·상업업무용)를 실시간 조회하는 Streamable HTTP MCP 서버입니다.

## 주요 도구 (7종)
- `build_pnu`: 19자리 필지고유번호(PNU) 생성
- `search_legal_dong_code`: 주소 -> 10자리 법정동코드 검색
- `get_building_title`: 건축물대장 표제부·총괄표제부·층별개요·지역지구구역 조회
- `lookup_building_by_address`: 지번 주소 원스톱 건축물대장·PNU 조회
- `get_land_use_regulations`: 브이월드 용도지역·지구·구역(국립공원·문화재 등) 조회
- `get_land_characteristics`: 브이월드 토지특성(지목·면적·도로접면·개별공시지가) 조회
- `get_real_estate_transactions`: 국토교통부 부동산 매매 실거래가 조회 (`land`/`detached`/`apt`/`villa`/`commercial`)

## 환경변수 (Render 설정)
- `DATA_GO_KR_API_KEY`: 공공데이터포털 일반 인증키 (건축HUB·법정동·실거래가 공용)
- `VWORLD_API_KEY`: 브이월드 오픈API 인증키
