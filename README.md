# Building Land MCP Server

국토교통부 건축HUB 건축물대장정보, 행정안전부 법정동코드, 브이월드(V-World) 토지이용계획·토지특성을 연동하는 원격 FastMCP (Streamable HTTP) 서버입니다.

## 사전 활용신청 (자동승인, 무료)
1. 공공데이터포털 (`DATA_GO_KR_API_KEY` 기존 키 재사용)
   - 국토교통부_건축HUB_건축물대장정보 서비스: https://www.data.go.kr/data/15134735/openapi.do
   - 행정안전부_행정표준코드_법정동코드: https://www.data.go.kr/data/15077871/openapi.do
2. 브이월드 오픈API (선택, `VWORLD_API_KEY`)
   - https://www.vworld.kr -> 오픈API -> 인증키 발급

## Render 배포 설정
- Runtime: Docker (Free / Singapore)
- Environment Variables:
  - `DATA_GO_KR_API_KEY` (필수)
  - `VWORLD_API_KEY` (선택)
- 헬스체크: `https://<your-service>.onrender.com/health`
- Gemini 커넥터 URL: `https://<your-service>.onrender.com/mcp`
