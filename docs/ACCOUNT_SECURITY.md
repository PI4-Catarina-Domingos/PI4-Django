# Conta pessoal e recuperação

Quatro POST JSON em /api/v1/auth/password/ com os sufixos request (email), reset (token, newPassword), change (currentPassword, newPassword) e sessions (currentPassword). Obter CSRF em /api/v1/auth/csrf. Os dois últimos usam exclusivamente a conta da sessão Web. Não recebem identificadores de terceiros. O último encerra as demais sessões Web e móveis. A troca de palavra-passe encerra todas, sem iniciar outra sessão.

## Contrato de segurança

O serviço existente valida a complexidade e grava scrypt com novo sal. Um TimestampSigner Django assina UUID e nonce aleatório de 32 bytes com chave derivada de SECRET_KEY, email, UUID e hash atual. Validade de 1800 segundos. Não há armazenamento de tokens, tabela de recuperação ou migration. A rotação da palavra-passe invalida todos os links emitidos com a chave anterior. A conta fica bloqueada para atualização durante a verificação, alteração, auditoria e revogação. O login Web e móvel volta a conferir a versão da credencial sob o mesmo bloqueio antes de criar a sessão. A falha de auditoria reverte a operação quando a auditoria está ativa, como em staging.

A origem é fixa. O fragmento é removido antes de renderizar e enviado apenas no corpo do POST. Desativar a reescrita e o rastreio de ligações no fornecedor. Nunca recolher corpos, cabeçalhos de sessão ou mensagens nos registos de diagnóstico. O log da aplicação identifica operações e falhas de email sem destinatários. A auditoria usa PASSWORD_RESET e SESSIONS_REVOKE sem valores.

As respostas 202 a endereços válidos são iguais. Pesquisa e envio decorrem fora do pedido, com dois trabalhadores e 16 vagas por processo. O limite é de três envios por endereço, cinco tentativas de alteração ou gestão por conta e 30 pedidos por endereço de rede e ação por minuto. Usa a cache do guard existente. No desenho atual há um processo Gunicorn. Antes de escalar, adotar cache partilhada com incrementos atómicos e fila durável. Reinícios perdem tarefas em espera. Verificar a agregação de IP pelo proxy antes da abertura externa. Um 202 não comprova a entrega.

## Ativação futura

1. Rever em conjunto as alterações Web e Django. Manter DJANGO_SECRET_KEY estável e secreto. Não existem alterações SQL ou dependência da 017.
2. Após autorização, disponibilizar Django com recuperação desligada. As ações autenticadas de alteração de palavra-passe e sessões não dependem de SMTP. Publicar a interface compatível antes de ativar os pedidos.
3. No ambiente staging configurar PI4_SMTP_HOST, PI4_SMTP_USER, PI4_SMTP_PASSWORD e PI4_SMTP_FROM com remetente verificado. PI4_SMTP_PORT usa 587 por omissão, STARTTLS obrigatório. Confirmar saída de rede permitida pelo plano. Só depois ativar PI4_RECOVERY_ENABLED=true. Sem os valores obrigatórios o arranque falha. Sem a opção ativa, pedido e reposição devolvem 503.
4. Validar entrega real numa caixa sintética autorizada, expiração, uso único e regresso ao login. A origem permitida é https://catarinadomingoslab.vercel.app. O Portal usa /clinic e os perfis internos /admin. Para as apps, uma futura ligação ao navegador pode reutilizar estas rotas. Não foram adicionados deep links ou novas APIs móveis.
5. Desativar a opção de recuperação para suspender pedidos e reposições. A reversão da versão não recupera senhas nem sessões revogadas.

Ensaios locais com PI4_DB_TARGET=test e python manage.py test. Email Django locmem e dados sintéticos. Nenhum envio externo. Referência de revisão [OWASP Forgot Password](https://cheatsheetseries.owasp.org/cheatsheets/Forgot_Password_Cheat_Sheet.html).

