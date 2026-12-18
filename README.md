# Jogo da Forca — Último dia antes das férias

Versão preparada para Vercel + FastAPI + Upstash Redis.

## Arquivos
- `app.py`: API Python e regras do jogo.
- `index.html`: interface original do jogo.
- `requirements.txt`: dependências da aplicação.
- `.python-version`: versão do Python usada na Vercel.

## Publicação
1. Crie um repositório GitHub e envie os arquivos deste projeto para a raiz do repositório.
2. Importe o repositório na Vercel e faça o deploy.
3. No projeto Vercel, instale/conecte a integração Upstash Redis.
4. Confirme que as variáveis `KV_REST_API_URL` e `KV_REST_API_TOKEN` (ou `UPSTASH_REDIS_REST_URL` e `UPSTASH_REDIS_REST_TOKEN`) estão disponíveis.
5. Faça um novo deploy após conectar o banco.
6. Abra a URL de produção e teste com dois dispositivos.

O estado da partida fica em uma única chave Redis compartilhada. As alterações são protegidas por um lock curto para evitar que duas jogadas simultâneas sobrescrevam uma à outra.

## Observação
O link de produção é acessível publicamente a quem o receber. Compartilhe apenas com os participantes. Esta versão não inclui autenticação ou senha de sala.
