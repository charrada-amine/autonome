# Guide de déploiement sur Render

Ce guide vous explique comment déployer l'application Autonome DXF Cleaner sur Render.

## 📋 Prérequis

1. Un compte sur [Render](https://dashboard.render.com/)
2. Votre code doit être dans un dépôt Git (GitHub, GitLab, ou Bitbucket)
3. Node.js et Python installés localement (pour tester avant le déploiement)

## 🚀 Étapes de déploiement

### Étape 1 : Préparer votre dépôt Git

Assurez-vous que tous vos fichiers sont commités et poussés vers votre dépôt :

```bash
git add .
git commit -m "Préparation pour déploiement Render"
git push
```

### Étape 2 : Créer un nouveau service sur Render

1. Connectez-vous à [Render Dashboard](https://dashboard.render.com/)
2. Cliquez sur **"New +"** → **"Blueprint"** (ou **"Web Service"** si vous préférez)
3. Si vous choisissez **Blueprint** :
   - Connectez votre dépôt Git
   - Render détectera automatiquement le fichier `render.yaml`
   - Cliquez sur **"Apply"**
   
   Si vous choisissez **Web Service** :
   - Connectez votre dépôt Git
   - Configurez manuellement (voir Étape 3)

### Étape 3 : Configuration manuelle (si nécessaire)

Si vous n'utilisez pas le fichier `render.yaml`, configurez manuellement :

**Settings de base :**
- **Name** : `autonome-dxf-cleaner`
- **Environment** : `Python 3`
- **Build Command** :
  ```bash
  cd backend && pip install -r requirements.txt && cd ../frontend && npm ci && npm run build && mkdir -p ../backend/app/static && cp -r dist/* ../backend/app/static/
  ```
- **Start Command** :
  ```bash
  cd backend && uvicorn app.main:app --host 0.0.0.0 --port $PORT
  ```

**Variables d'environnement :**
- `PYTHON_VERSION` : `3.11.0` (optionnel)

**Disque persistant :**
- Cliquez sur **"Advanced"** → **"Persistent Disk"**
- **Name** : `autonome-data`
- **Mount Path** : `/opt/render/project/src/backend/data`
- **Size** : `1 GB` (ou plus selon vos besoins)

### Étape 4 : Déployer

1. Cliquez sur **"Create Web Service"** (ou **"Apply"** pour Blueprint)
2. Render va automatiquement :
   - Cloner votre dépôt
   - Installer les dépendances Python
   - Installer les dépendances Node.js
   - Builder le frontend
   - Copier les fichiers statiques dans le backend
   - Démarrer l'application

### Étape 5 : Vérifier le déploiement

Une fois le déploiement terminé :
1. Render vous donnera une URL (ex: `https://autonome-dxf-cleaner.onrender.com`)
2. Visitez cette URL pour voir votre application
3. Testez l'endpoint de santé : `https://votre-url.onrender.com/healthz`
4. Testez l'API : `https://votre-url.onrender.com/docs`

## 🔧 Configuration du frontend

Le frontend détecte automatiquement l'environnement :
- **Développement** : Utilise `http://127.0.0.1:8000`
- **Production** : Utilise l'URL relative (même domaine que le backend)

## 📁 Structure des fichiers

```
autonome/
├── render.yaml          # Configuration Render (Blueprint)
├── .renderignore        # Fichiers à ignorer lors du déploiement
├── backend/
│   ├── app/
│   │   ├── main.py      # API FastAPI (modifié pour servir le frontend)
│   │   └── static/      # Fichiers frontend buildés (créé pendant le build)
│   ├── requirements.txt
│   └── config.yaml
└── frontend/
    ├── package.json
    └── src/
```

## ⚠️ Notes importantes

1. **Disque persistant** : Les fichiers DXF uploadés sont stockés sur le disque persistant configuré. Ils seront conservés même après un redéploiement.

2. **Timeout** : Render a un timeout de 300 secondes pour les requêtes. Si le traitement de vos fichiers DXF prend plus de temps, vous devrez peut-être augmenter cette limite ou utiliser un service de queue.

3. **Variables d'environnement** : Si vous avez besoin de variables d'environnement (clés API, etc.), ajoutez-les dans la section "Environment" de votre service Render.

4. **Build automatique** : Par défaut, Render reconstruit votre application à chaque push sur la branche principale. Vous pouvez modifier ce comportement dans les paramètres.

5. **Logs** : Vous pouvez voir les logs de votre application dans l'onglet "Logs" du dashboard Render.

## 🐛 Dépannage

### L'application ne démarre pas
- Vérifiez les logs dans Render Dashboard
- Assurez-vous que `PYTHON_VERSION` est correct
- Vérifiez que toutes les dépendances sont dans `requirements.txt`

### Le frontend ne se charge pas
- Vérifiez que le build du frontend s'est bien terminé
- Vérifiez que les fichiers sont bien copiés dans `backend/app/static/`
- Consultez les logs du build dans Render

### Erreur 404 sur les routes
- Vérifiez que la route catch-all est bien définie en dernier dans `main.py`
- Assurez-vous que `index.html` existe dans `backend/app/static/`

### Les fichiers ne sont pas persistés
- Vérifiez que le disque persistant est bien monté
- Vérifiez que le chemin de montage est correct (`/opt/render/project/src/backend/data`)

## 🔄 Mise à jour

Pour mettre à jour votre application :
1. Faites vos modifications localement
2. Testez en local
3. Commitez et poussez vers votre dépôt
4. Render redéploiera automatiquement

## 📞 Support

Pour plus d'aide :
- [Documentation Render](https://render.com/docs)
- [Support Render](https://render.com/support)

